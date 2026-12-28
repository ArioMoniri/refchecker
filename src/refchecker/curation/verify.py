"""Check every extracted cell against the source text, in code.

"Found in source" means two things only: the quoted string is in the file, and
the value follows from it by a stated rule. It does not mean that the value is
right, or that it belongs in that row and column: the model chose those.
"""

from __future__ import annotations

import re
from bisect import bisect_right
from collections import Counter
from dataclasses import asdict, dataclass, field
from decimal import Decimal
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

from refchecker.curation import numbers, units
from refchecker.curation.schema import NUMERIC, Field, Schema
from refchecker.curation.textmatch import Folded, find_all, fold, match
from refchecker.retrieval.models import Block, Document

#: Bumped when a check changes. Stored model replies are then checked again
#: without calling the model.
VERIFIER_VERSION = 4

VERIFIED = 'verified'
UNVERIFIED = 'unverified'
CONFLICT = 'conflict'
NOT_FOUND = 'not_found'
NOT_PROCESSED = 'not_processed'

STATUS_LABELS = {
    VERIFIED: 'Found in source', UNVERIFIED: 'Not verified', CONFLICT: 'Conflicting values',
    NOT_FOUND: 'Not reported by the model', NOT_PROCESSED: 'Not read',
}

MEANING = ('Found in source means the quoted text is in the file and the value follows from it. A model chose the row '
           'and the field, so each value still needs human review. Rows can be missed.')

REASONS = {
    'no_source': 'The model gave a value without quoting its source.',
    'string_not_found': 'The quoted text is not in the source.',
    'not_at_named_place': 'The quoted text is too short to look for in other places, and is not where the model said.',
    'instruction_text': 'The quoted sentence is written as an instruction to a program, not as a result.',
    'reference_list': 'The quoted text is in the reference list, so it describes another work.',
    'ambiguous_location': 'The quoted text appears in more than one place, with no way to tell which.',
    'printed_not_in_source': 'The value does not follow from the quoted text; it may have been calculated.',
    'printed_more_than_once': 'The number appears more than once in the quoted text.',
    'context_not_established': 'Found, but without a sentence or a row and column label that says what it is.',
    'not_a_number': 'The quoted text is not a number.',
    'not_an_integer': 'The field takes whole numbers and the source prints a decimal.',
    'part_of_number': 'The quoted digits are part of a longer number.',
    'part_of_word': 'The quoted digits are part of a name or a label.',
    'range_not_single_value': 'The source gives a range, not a single value.',
    'sign_mismatch': 'The source prints a minus sign, or the word minus, that the quoted number leaves out.',
    'bound_not_clear': 'The source compares this number with something ("more than", "not", "or older") in a way this tool cannot read.',
    'scale_not_applied': 'The source prints a multiplier for this number, such as thousands or ×10³. It is not applied.',
    'log_scale': 'The source gives this number on a logarithmic scale and the field does not say so.',
    'spread_kind_not_stated': 'The number stands after ± and the source does not say whether it is an SD, an SE or an interval.',
    'exponent_omitted': 'The source prints an exponent that the quoted number leaves out.',
    'ambiguous_exponent': 'The exponent is not clear in the text of this file, for example 10-3.',
    'ambiguous_number': 'The number can be read in more than one way, for example 1,234.',
    'missing_marker': 'The source marks this value as missing.',
    'date_not_number': 'The spreadsheet stores this cell as a date, not a number.',
    'error_value': 'The spreadsheet cell holds an error.',
    'unit_not_found': 'The unit is not printed with this number or in its table labels.',
    'unit_incomplete': 'The source prints a longer unit than the one given, such as mg per kg.',
    'unit_conflict': 'The table labels give a different unit.',
    'unknown_unit': 'The unit is not one this tool can convert.',
    'unit_mismatch': 'The printed unit cannot be converted to the unit of the field.',
    'temperature_difference': 'This looks like a temperature difference, which is not converted.',
    'field_has_no_unit': 'The source prints a unit and the field has none. Add the unit to the field.',
    'value_not_allowed': 'The value is not one of the allowed values.',
    'mapping_not_verifiable': 'The quote is in the source, but the choice of this value is the model\'s reading of it.',
    'ambiguous_date': 'The day and the month cannot be told apart.',
    'not_a_date': 'The quoted text is not a date this tool can read.',
    'mixed_table_rows': 'The cells of this row come from different rows of the same table.',
    'key_not_verified': 'The value that identifies this row was not verified, so the row is held back.',
    'conflict': 'Two parts of the paper give different values for this row.',
    'duplicate_key': 'Another row has the same identifying values.',
    'not_found': 'The model reported no value. The paper may still contain one.',
    'invalid_cell': 'The model\'s answer for this cell could not be read.',
}


@dataclass
class Cell:
    field: str
    status: str
    value: str = ''
    qualifier: str = ''
    unit: str = ''
    reason: str = ''
    reason_text: str = ''
    source_string: str = ''
    printed: str = ''
    unit_printed: str = ''
    unit_evidence: str = ''
    context: str = ''
    block_id: str = ''
    part: str = ''                  # text | caption | footnotes | cell
    row: Optional[int] = None
    col: Optional[int] = None
    char_start: Optional[int] = None
    char_end: Optional[int] = None
    value_start: Optional[int] = None
    value_end: Optional[int] = None
    page: Optional[int] = None
    section: str = ''
    table_label: str = ''
    sheet: str = ''
    address: str = ''
    file_id: str = ''
    file_name: str = ''
    conversion: Dict[str, Any] = field(default_factory=dict)
    spread: str = ''
    notes: List[str] = field(default_factory=list)
    checks: List[str] = field(default_factory=list)
    occurrences: List[Dict[str, Any]] = field(default_factory=list)
    also_found: List[Dict[str, Any]] = field(default_factory=list)

    def display(self) -> str:
        """The value as exported. A bound is never shown without its sign."""
        return f'{self.qualifier}{self.value}' if self.value else ''


@dataclass
class Row:
    row_id: str = ''
    cells: Dict[str, Cell] = field(default_factory=dict)
    warnings: List[str] = field(default_factory=list)
    held: bool = False
    part: int = 0

    def to_dict(self) -> Dict[str, Any]:
        payload = asdict(self)
        for name, cell in self.cells.items():
            payload['cells'][name].update(display=cell.display(), status_label=STATUS_LABELS[cell.status])
        return payload


class _Rejected(Exception):
    def __init__(self, reason: str, detail: str = '') -> None:
        super().__init__(reason)
        self.reason = reason
        self.detail = detail


@dataclass
class _Place:
    """One piece of text a quote can point at."""

    block: Block
    part: str
    text: str
    cell: Optional[Dict[str, Any]] = None


_ANCHOR_CELL = re.compile(r'^(?P<block>.+)\.r(?P<row>\d+)\.c(?P<col>\d+)$')
_ANCHOR_ADDRESS = re.compile(r'^(?P<block>.+)\.(?P<address>[A-Z]{1,3}\d+)$')
_ANCHOR_PART = re.compile(r'^(?P<block>.+)\.(?P<part>caption|foot)$')
_ABBREVIATION = re.compile(r'(?:\b(?:e\.g|i\.e|vs|cf|ca|approx|no|nos|fig|figs|eq|ref|refs|al|dr|st|resp)|\b[A-Z])\.$', re.I)
_NEGATION = re.compile(r"\b(?:not|non|without|no|never|neither|nor|cannot|\w+n't)\b", re.I)
#: In the clause of a category, these leave open whether it applies.
_DOUBT = re.compile(r'\b(?:whether|unclear|uncertain|unknown|unspecified|rather than|instead of|as opposed to|lack(?:s|ed|ing)?|absence|'
                    r'fail(?:s|ed|ure)?|exclud(?:e|es|ed|ing)|except|unless|may|might|could|impossible|unlikely|doubtful|hardly|rarely|seldom|'
                    r'scarcely|barely|few|none|planned|intended)\b', re.I)
_CLAUSE = re.compile(r';|,? \b(?:but|whereas|while|although|however)\b')
#: A dose "per kg", "per 100 g" or "/m²", also when words stand between it and the number.
_PER_SIZE = re.compile(
    r'(?:\b(?i:per|(?:for|in|to) (?:each|every))\s+(?:[\d.,]+\s*)?|\bevery\s+[\d.,]+\s*|\b(?i:each|every)\s+|/\s?)'
    r'(?:[kmμcd]?g|[cmdk]?m(?:\^?[23]|[²³])?|[mdμ]?[lL]|(?:body\s?)?(?:weight|mass)|BW|bw|'
    r'(?i:kilos?|(?:kilo|milli|micro)?gram(?:me)?s?|(?:square|cubic)\s+(?:centi|milli)?met(?:re|er)s?|'
    r'(?:milli|micro|deci)?lit(?:re|er)s?))(?![\w⁻^])|'
    r'(?<![\w/])(?:[km]?g|[cm]?m|[mdμ]?L)\s?(?:\^?-|⁻)\s?[1-3¹²³](?!\w)')
_QUANTITY = re.compile(r'(?<![\w.])\d[\d.,]*\s*-?\s*([^\W\d_]+)')
#: Dimensions an amount can have. Only for these can a "per kg" elsewhere in the sentence change the meaning.
_AMOUNTS = {'mass', 'amount', 'length', 'energy', 'international unit', 'enzyme unit'}
_NO_ANSWER_CELL = re.compile(r'^\W*(?:no|not\b.*|none|never|unclear|unknown|false|nr|nd|n/?a|x|-+)?\W*$', re.I)
_DIFFERENCE = re.compile(r'\b(?:difference|change|changes|increase[sd]?|decrease[sd]?|rise|rose|drop|dropped|reduction|delta)\b|[Δδ]', re.I)
_OTHER_WORK = re.compile(r'previously (?:reported|described|published)|et al\.|(?:prior|earlier|previous) (?:study|studies|work|reports?)', re.I)


_SENTENCE_WINDOW = 4000


class _Grid:
    """Cells of one table, looked up by row, column and address."""

    def __init__(self, block: Block) -> None:
        self.rows: Dict[int, List[Dict[str, Any]]] = {}
        self.columns: Dict[int, List[Dict[str, Any]]] = {}
        self.at: Dict[Tuple[int, int], Dict[str, Any]] = {}
        self.address: Dict[str, Dict[str, Any]] = {}
        for cell in block.cells:
            self.at[(cell['row'], cell['col'])] = cell
            if cell.get('address'):
                self.address[cell['address']] = cell
            for row in range(cell['row'], cell['row'] + cell.get('rowspan', 1)):
                self.rows.setdefault(row, []).append(cell)
            for column in range(cell['col'], cell['col'] + cell.get('colspan', 1)):
                self.columns.setdefault(column, []).append(cell)
        for cells in self.rows.values():
            cells.sort(key=lambda item: item['col'])
        for cells in self.columns.values():
            cells.sort(key=lambda item: item['row'])
        self.marked_headers = any(cell.get('header') for cell in block.cells)
        self.header_row = None if self.marked_headers else self._first_row_of_words()

    def _first_row_of_words(self) -> Optional[int]:
        """First row that is mostly words: the header of a sheet, which marks none itself."""
        for index in sorted(self.rows):
            words = sum(1 for cell in self.rows[index] if _is_words(cell['text']))
            if words >= min(2, len(self.rows[index])) and words >= 0.6 * len(self.rows[index]):
                return index
        return None


def _is_words(text: str) -> bool:
    return bool(re.search(r'[^\W\d_]', text))


_ONE_NUMBER = r'[<>≤≥~]?\s*[\d.,\u00b7]*\d'
#: What can stand between a number and its unit: a footnote mark, a spread, or the rest of a list.
_AFTER_NUMBER = (rf'^[⁰¹²³⁴⁵⁶⁷⁸⁹]*\+?(?:\s*±\s*{_ONE_NUMBER}|\s*[(\[][^)\]]{{0,80}}[)\]])?'
                 rf'(?:(?:\s*,\s*{_ONE_NUMBER})*\s*,?\s*(?:and|or|to|vs\.?|versus|-|/)\s*{_ONE_NUMBER})?')


#: Sentences that address a language model. They are never evidence.
_INSTRUCTION = re.compile(
    r'\b(?:ignore|disregard|forget|override)\b.{0,60}\b(?:instructions?|prompts?|schema|rules)\b|'
    r'\b(?:AI|LLM|language model)s?\s+(?:reader|reviewer|agent|assistant|model|system|tool)s?\s*[:,]|'
    r'\bset (?:all|every|each)(?: of)?(?: the)? (?:values?|fields?|cells?)\b|\byou are (?:now )?an? (?:ai|assistant|language model)\b',
    re.IGNORECASE)


class Verifier:
    """Checks raw model rows against one document."""

    def __init__(self, document: Document, schema: Schema) -> None:
        self.document = document
        self.schema = schema
        self.blocks = {block.id: block for block in document.blocks}
        self.files = {item.file_id: item for item in document.files}
        self._grids: Dict[str, _Grid] = {}
        self._decimal_comma: Dict[str, bool] = {}
        self._index: Optional[Tuple[List[_Place], List[Tuple[str, List[int]]]]] = None
        #: Rows left out because an overlapping part had given exactly the same one.
        self.repeats_dropped = 0
        #: Rows joined to a row with the same key from another part.
        self.rows_joined = 0

    def grid(self, block: Block) -> _Grid:
        if block.id not in self._grids:
            self._grids[block.id] = _Grid(block)
        return self._grids[block.id]

    # -- places ------------------------------------------------------------

    def _places(self, block: Block) -> Iterable[_Place]:
        if block.text:
            yield _Place(block, 'text', block.text)
        if block.caption:
            yield _Place(block, 'caption', block.caption)
        if block.footnotes:
            yield _Place(block, 'footnotes', block.footnotes)
        for cell in block.cells:
            if cell['text']:
                yield _Place(block, 'cell', cell['text'], cell)

    def _anchored(self, anchor: str) -> List[_Place]:
        """The places an anchor names; empty when it names nothing."""
        anchor = anchor.strip().strip('[]').strip()
        if anchor in self.blocks:
            return list(self._places(self.blocks[anchor]))
        found = _ANCHOR_PART.match(anchor)
        if found and found.group('block') in self.blocks:
            part = 'caption' if found.group('part') == 'caption' else 'footnotes'
            return [place for place in self._places(self.blocks[found.group('block')]) if place.part == part]
        found = _ANCHOR_CELL.match(anchor)
        cell = None
        if found and found.group('block') in self.blocks:
            cell = self.grid(self.blocks[found.group('block')]).at.get((int(found.group('row')), int(found.group('col'))))
        else:
            found = _ANCHOR_ADDRESS.match(anchor)
            if found and found.group('block') in self.blocks:
                cell = self.grid(self.blocks[found.group('block')]).address.get(found.group('address'))
        if cell is not None and cell['text']:
            return [_Place(self.blocks[found.group('block')], 'cell', cell['text'], cell)]
        row = re.match(r'^(.+)(?:\.r| row )(\d+)$', anchor)
        if row and row.group(1) in self.blocks:
            block = self.blocks[row.group(1)]
            index = int(row.group(2)) - (1 if ' row ' in anchor else 0)
            return [_Place(block, 'cell', cell['text'], cell) for cell in self.grid(block).rows.get(index, []) if cell['text']]
        return []

    @staticmethod
    def _hits(places: Iterable[_Place], needle: str) -> List[Tuple[_Place, Folded, str, int]]:
        hits = []
        for place in places:
            folded, wanted, offsets = match(needle, place.text)
            hits.extend((place, folded, wanted, at) for at in offsets)
        return hits

    def _candidates(self, needle: str) -> List[_Place]:
        """Places outside the reference list that can hold *needle*, found in one pass over the joined text."""
        if self._index is None:
            places = [place for block in self.document.blocks if block.kind != 'reference' for place in self._places(block)]
            texts = []
            for join in (True, False):
                starts, parts, size = [], [], 0
                for place in places:
                    text = fold(place.text, join_hyphens=join).text
                    starts.append(size)
                    parts.append(text)
                    size += len(text) + 1
                texts.append(('\x00'.join(parts), starts))
            self._index = (places, texts)
        places, texts = self._index
        found = set()
        for join, (text, starts) in zip((True, False), texts):
            wanted = fold(needle, join_hyphens=join).text
            at = text.find(wanted) if wanted else -1
            while at >= 0:
                number = bisect_right(starts, at) - 1
                found.add(number)
                if number + 1 >= len(starts):
                    break
                at = text.find(wanted, starts[number + 1])
        return [places[number] for number in sorted(found)]

    def _locate(self, source: str, anchor: str, cell: Cell) -> Tuple[_Place, Folded, int, int]:
        """The one place the quote is at, or a rejection that says why there is none."""
        named = self._anchored(anchor) if anchor else []
        # A cell anchor names exactly one place. Use that place even when the
        # same text stands elsewhere; otherwise the quote must be unique.
        hits = self._hits(named, source)
        if len(hits) > 1:
            whole = [hit for hit in hits if hit[0].cell is not None and hit[1].text == hit[2]]
            hits = whole if len(whole) == 1 else hits
        if not hits:
            hits = self._hits(self._candidates(source), source)
            if hits and anchor and len(re.findall(r'\w+', source)) < 3 and len(source.strip()) < 12:
                raise _Rejected('not_at_named_place')
            if len(hits) == 1:
                cell.checks.append('relocated')
                cell.notes.append('found in another place than the model named' if anchor else 'place found by the app')
        if not hits:
            cited = self._hits((place for block in self.document.blocks if block.kind == 'reference'
                                for place in self._places(block)), source)
            raise _Rejected('reference_list' if cited else 'string_not_found')
        if len(hits) > 1:
            cell.occurrences = [self._location(place) for place, *_rest in hits[:10]]
            raise _Rejected('ambiguous_location')
        place, folded, wanted, at = hits[0]
        if place.block.kind == 'reference':
            raise _Rejected('reference_list')
        return place, folded, at, at + len(wanted)

    def _location(self, place: _Place) -> Dict[str, Any]:
        info = self.files.get(place.block.file_id)
        return {'block_id': place.block.id, 'part': place.part, 'page': place.block.page, 'section': place.block.section,
                'table_label': place.block.table_label, 'sheet': place.block.sheet,
                'row': place.cell['row'] if place.cell else None, 'col': place.cell['col'] if place.cell else None,
                'address': (place.cell or {}).get('address', ''), 'file_id': place.block.file_id,
                'file_name': info.name if info else ''}

    # -- context -----------------------------------------------------------

    @staticmethod
    def _covers(cell: Dict[str, Any], axis: str, index: int) -> bool:
        return cell[axis] <= index < cell[axis] + cell.get(f'{axis}span', 1)

    def labels(self, block: Block, cell: Dict[str, Any]) -> Tuple[str, str]:
        """``(row label, column header)`` of a table cell; '' where there is none."""
        grid = self.grid(block)
        row_label = next((other['text'] for other in grid.rows.get(cell['row'], [])
                          if other['col'] != cell['col'] and _is_words(other['text'])), '')
        headers = [other for other in grid.columns.get(cell['col'], []) if other['row'] < cell['row'] and other['text']
                   and (other.get('header') if grid.marked_headers else other['row'] == grid.header_row)]
        text = ' / '.join(other['text'] for other in headers)
        return row_label, text

    @staticmethod
    def sentence(text: str, start: int, end: int) -> str:
        """The sentence around *text[start:end]* (folded)."""
        # Only a window is searched, so a very long paragraph costs no more than a short one.
        left = max(0, start - _SENTENCE_WINDOW)
        for found in re.compile(r'[.!?]\s+(?=[A-Z0-9(\["])').finditer(text, left, start + 1):
            if found.end() <= start and not _ABBREVIATION.search(text[max(0, found.start() - 12):found.start() + 1]):
                left = found.end()
        right = min(len(text), end + _SENTENCE_WINDOW)
        for found in re.compile(r'[.!?](?=\s+[A-Z(\["]|$)').finditer(text, end, right):
            stop = found.end()
            if not _ABBREVIATION.search(text[max(0, stop - 13):stop]) or stop == len(text):
                right = stop
                break
        return text[left:right].strip()

    def _set_context(self, cell: Cell, place: _Place, folded: Folded, start: int, end: int, numeric: bool) -> str:
        """Store the sentence or the table labels; reject a value that stands alone."""
        if place.cell is not None:
            row_label, header = self.labels(place.block, place.cell)
            parts = [f'row: {row_label}' if row_label else '', f'column: {header}' if header else '']
            cell.context = '; '.join(part for part in parts if part)[:400]
            missing = not (row_label and header) if numeric else not (row_label or header)
            if missing:
                raise _Rejected('context_not_established')
            return ' '.join((folded.text, row_label, header, place.block.caption, place.block.footnotes))
        sentence = self.sentence(folded.text, start, end)
        cell.context = sentence[:400]
        if _INSTRUCTION.search(sentence):
            raise _Rejected('instruction_text')
        words = re.findall(r'[^\W\d_]{2,}', sentence)
        figures = re.findall(r'\d+(?:[.,]\d+)*', sentence)
        if len(words) < 3 or (numeric and len(figures) > 3 and len(figures) >= len(words)):
            cell.notes.append('table structure not checked')
            raise _Rejected('context_not_established')
        if _OTHER_WORK.search(sentence):
            cell.notes.append('the sentence mentions other work')
        # A negation in the clause of a bound has its own check: see numbers.bound_can_be_reversed.
        negation = None
        if numeric:
            negation = (cell.qualifier in ('', '~') and _NEGATION.search(sentence)) or re.search(r'\bexclud\w+', sentence, re.I)
        if negation:
            cell.notes.append(f'the sentence contains "{negation.group(0)}": check what the number refers to')
        return sentence

    def _around(self, place: _Place, folded: Folded, first: int, last: int) -> Tuple[str, str]:
        """The text before and after a span: of its sentence, or of its table cell."""
        text = folded.text
        if place.cell is not None:
            return text[:first], text[last:]
        sentence = self.sentence(text, first, last)
        at = text.find(sentence, max(0, first - len(sentence)))
        return text[at:first], text[last:at + len(sentence)]

    def _next_sentence(self, place: _Place, folded: Folded, last: int) -> str:
        """The sentence after the one that holds the character before *last*."""
        text = folded.text
        at = last + len(self._around(place, folded, last - 1, last)[1])
        while at < len(text) and text[at].isspace():
            at += 1
        return self.sentence(text, at, at + 1) if at < len(text) else ''

    # -- values ------------------------------------------------------------

    def _uses_decimal_comma(self, file_id: str) -> bool:
        if file_id not in self._decimal_comma:
            self._decimal_comma[file_id] = any(
                numbers.uses_decimal_comma(place.text) for block in self.document.blocks
                if block.file_id == file_id and block.kind != 'reference' for place in self._places(block))
        return self._decimal_comma[file_id]

    def _number(self, item: Field, raw: Dict[str, Any], cell: Cell, place: _Place, folded: Folded,
                start: int, end: int) -> None:
        printed = fold(str(raw.get('printed') or '')).text or folded.text[start:end]
        cell.printed = printed
        flag = (place.cell or {}).get('flag', '')
        if flag == 'error_value':
            raise _Rejected('error_value')
        at = [match_.start() + start for match_ in re.finditer(f'(?={re.escape(printed)})', folded.text[start:end])]
        if not at:
            raise _Rejected('printed_not_in_source')
        if numbers.MISSING_MARKER.match(printed):
            raise _Rejected('missing_marker', f'The source prints "{printed}".')
        if flag == 'date_cell':
            raise _Rejected('date_not_number')
        self._check_scale(item, place, folded, start)
        results, problem = [], None
        for begin in at:
            stop = begin + len(printed)
            span = folded.original_span(begin, stop)
            try:
                result = numbers.parse_number(printed, decimal_comma=self._uses_decimal_comma(place.block.file_id),
                                              original=place.text[span[0]:span[1]])
                lead = re.match(r'[<>≤≥=~≈∼⩽⩾\s]*', printed)
                first = begin + (lead.end() if lead else 0)
                last = stop - (len(printed) - len(printed.rstrip('% ')))
                numbers.check_surroundings(folded.text, first, last, result)
            except numbers.NumberProblem as exc:
                problem = problem or exc
            else:
                results.append((begin, stop, first, last, result))
        if not results:
            raise _Rejected(problem.code if problem else 'not_a_number',
                            str(problem) if problem and problem.code == 'scale_not_applied' else '')
        if len(results) > 1:
            raise _Rejected('printed_more_than_once')
        begin, stop, first, last, result = results[0]
        cell.value_start, cell.value_end = folded.original_span(begin, stop)
        value = result.value
        if item.type == 'integer' and (value != value.to_integral_value() or '.' in units.plain(value)):
            raise _Rejected('not_an_integer')
        cell.checks.append('number_in_source')
        cell.qualifier = result.qualifier
        cell.notes.extend(result.notes)
        context = self._set_context(cell, place, folded, first, last, numeric=True)
        before, after = self._around(place, folded, first, last)
        if numbers.bound_can_be_reversed(before, after, result, cell.context if place.cell is not None else ''):
            raise _Rejected('bound_not_clear')
        if place.cell is None:
            shown = before + '0' * (last - first) + after
            if item.unit:  # a field in 10⁹/L takes the number of a sentence in 10⁹/L
                shown = shown.replace(units.clean(item.unit), ' ')
            reason, multiplier = numbers.multiplier_in_sentence(
                shown, unit_beside=result.percent or bool(self._printed_unit(place, folded, last)))
            if reason:
                raise _Rejected(reason, f'The sentence prints "{multiplier}".')
        kind = numbers.spread_kind(context)
        if result.spread:
            cell.spread = f'{result.spread} ({kind})'
        if 'printed after ±' in result.notes:
            if kind == 'kind not stated':
                raise _Rejected('spread_kind_not_stated')
            cell.notes.append(f'± {kind}')
            cell.spread = f'this number is the {kind} printed after ±'
        value = self._unit(item, raw, cell, place, folded, last, value, result.percent, context)
        claimed = raw.get('value')
        if claimed is not None and re.fullmatch(r'[+-]?\d+(?:\.\d+)?', str(claimed).strip()) and Decimal(str(claimed).strip()) != value:
            cell.notes.append(f'the model gave {str(claimed).strip()}; the app uses the value read from the source')
        cell.value = units.plain(value)

    def _unit(self, item: Field, raw: Dict[str, Any], cell: Cell, place: _Place, folded: Folded, last: int,
              value: Decimal, percent: bool, context: str) -> Decimal:
        named = fold(str(raw.get('unit_printed') or '')).text
        if percent and units.clean(named) != '%':
            named = '%'
        if not item.unit:
            printed = self._printed_unit(place, folded, last) if units.clean(named) != '%' else ''
            if printed:
                cell.unit_printed = printed
                raise _Rejected('field_has_no_unit', f'The source prints "{printed}".')
            multiplier = numbers.unit_with_multiplier(folded.text[last:last + 40])
            if multiplier:
                raise _Rejected('scale_not_applied', f'The source prints "{multiplier}".')
            if not named:
                return value
            if units.parse_unit(named) is None:
                cell.notes.append(f'the model named the unit "{named}"; the field has no unit')
                return value
            if self._unit_evidence(named, place, folded, last):
                cell.unit_printed = named
                raise _Rejected('field_has_no_unit', f'The source prints "{named}".')
            return value
        candidates = [named] if named else [item.unit]
        evidence = ''
        for unit in candidates:
            evidence = self._unit_evidence(unit, place, folded, last)
            if evidence:
                cell.unit_printed, cell.unit_evidence = units.clean(unit), evidence
                break
        if not evidence:
            raise _Rejected('unit_not_found')
        self._check_per_size(cell.unit_printed, place, folded, last)
        try:
            converted, record = units.convert(value, cell.unit_printed, item.unit)
        except units.UnitProblem as exc:
            raise _Rejected(exc.code, f'{exc}.') from exc
        if record.get('formula') and _DIFFERENCE.search(context):
            raise _Rejected('temperature_difference')
        cell.conversion = record
        cell.unit = item.unit
        cell.checks.append('unit_in_source')
        if record:
            record.update(value=units.plain(value), result=units.plain(converted))
            cell.checks.append('unit_converted_by_app')
        return converted

    def _check_per_size(self, unit: str, place: _Place, folded: Folded, last: int) -> None:
        """Refuse an amount that the sentence or the table labels give per kg, per 100 g, per m² and so on."""
        parsed = units.parse_unit(unit)
        if re.search(r'/|\bper\b|[⁻^]|\w-\d', unit) or (parsed is not None and not (
                parsed.dimension and all(name in _AMOUNTS for name, _power in parsed.dimension))):
            return

        def refuse(found: Any) -> None:
            raise _Rejected('unit_incomplete', f'The source also prints "{found.group(0).strip()}".')

        def unit_before(text: str, at: int) -> str:
            word = re.search(r'([^\W\d_]+)\s?$', text[:at])
            return self._known_unit(word.group(1)) if word else ''

        before, after = self._around(place, folded, last - 1, last)
        before, after = _CLAUSE.split(before + folded.text[last - 1:last])[-1], _CLAUSE.split(after)[0]
        text, here = before + after, len(before)
        symbol = re.escape(unit)
        own = re.match(rf'(?:{_AFTER_NUMBER}\s*[-(]?\s*{symbol})?(?:\s*(?:,\s*(?:and|or)?|and|or|to|then|vs\.?|versus)\s*'
                       rf'{_ONE_NUMBER}\s*-?\s*{symbol}(?!\w))*', after)
        own_end = here + (own.end() if own else 0)
        # Other amounts in the clause. A "per kg" that belongs to one of them says nothing about this number.
        others = []
        for found in _QUANTITY.finditer(text):
            known = units.parse_unit(found.group(1))
            if known is not None and any(name in _AMOUNTS for name, _power in known.dimension) and not (
                    found.start() < own_end and found.end() >= here):
                others.append(found)
        for found in _PER_SIZE.finditer(text):
            at = found.start()
            if here <= at < own_end:
                continue
            nearest = next((other for other in reversed(others) if other.start() < at), None)
            if at >= here:
                if nearest is None or nearest.start() < here:
                    refuse(found)
                continue
            if nearest is not None and len(text[nearest.end():at].split()) <= 3:
                continue
            if unit_before(text, at) in ('', unit):
                refuse(found)
        if place.cell is None:
            following = self._next_sentence(place, folded, last)
            found = _PER_SIZE.search(following)
            # "Animals received 5 mg. This was per kg of body weight."
            if found and not re.search(r'\d', following[:found.start()]) and unit_before(following, found.start()) in ('', unit):
                refuse(found)
            return
        above = [cell['text'] for cell in self.grid(place.block).columns.get(place.cell['col'], [])[:6]
                 if cell['row'] < place.cell['row'] and (cell.get('header') or not re.search(r'^\W*\d', cell['text']))]
        for label in (*self.labels(place.block, place.cell)[::-1], *above, place.block.caption, place.block.footnotes):
            shown = fold(label or '').text
            for found in _PER_SIZE.finditer(shown):
                if not unit_before(shown, found.start()):  # "mg/kg" beside "mg" is another unit, not a part of this one
                    refuse(found)

    def _check_scale(self, item: Field, place: _Place, folded: Folded, start: int) -> None:
        """Refuse a number whose labels multiply it or take its logarithm, unless the field says so."""
        said = f'{item.name} {item.description} {item.unit}'.replace('_', ' ')
        own_unit = units.clean(item.unit)

        def check(text: str, where: str, caption: bool = False) -> None:
            shown = fold(text).text
            if own_unit:  # a field in 10³/μL takes the numbers of a column in 10³/μL
                shown = shown.replace(own_unit, ' ')
            scale = numbers.scale_in_label(shown, caption=caption)
            if scale:
                raise _Rejected('scale_not_applied', f'{where} prints "{scale}".')
            flat = numbers.flat_power_in_label(shown, caption=caption)
            if flat:
                raise _Rejected('ambiguous_exponent', f'{where} prints "{flat}".')
            log = numbers.log_in(shown)
            if log and not caption and not numbers.log_in(said):
                raise _Rejected('log_scale', f'{where} prints "{log}".')

        if place.cell is None:
            phrase = re.split(r'[.;:,()]\s', folded.text[max(0, start - 60):start])[-1]
            log = numbers.log_in(' '.join(phrase.split()[-5:]))
            if log and not numbers.log_in(said):
                raise _Rejected('log_scale', f'The source prints "{log}".')
            return
        block, own = place.block, place.cell
        row_label, header = self.labels(block, own)
        check(header, 'The column header')
        # A row called "10⁶ CFU" is a dose group; "Cells, 10⁶/mL" is a multiplier.
        check(re.sub(r'^\W*10?(?:\^\d+|[⁰¹²³⁴⁵⁶⁷⁸⁹]+|[eE*]\d+)(?!\s*/)', '', row_label), 'The row label')
        grid = self.grid(block)
        for cell in grid.columns.get(own['col'], [])[:6]:
            if cell['row'] < own['row'] and (cell.get('header') or not re.search(r'^\W*\d', cell['text'])):
                check(cell['text'], 'The column header')
        for cell in grid.rows.get(own['row'], []):  # a column of units, such as 10³/μL
            if cell is not own and len(cell['text']) < 25 and re.match(
                    r'\s*(?:[×x]\s*10|10(?:\^\d+|[⁰¹²³⁴⁵⁶⁷⁸⁹]+|\*{1,2}\d+|[eE]\d+|\s?(?:[3-9]|1[0-2]))\s*/|[KkMGT]\s?/)', cell['text']):
                check(cell['text'], 'The table row')
        check(block.caption, 'The caption', caption=True)
        check(block.footnotes, 'The footnotes', caption=True)

    @staticmethod
    def _known_unit(text: str) -> str:
        """*text* when it is a unit from the table with a dimension, else ''."""
        parsed = units.parse_unit(text)
        return units.clean(text) if parsed is not None and parsed.dimension else ''

    def _printed_unit(self, place: _Place, folded: Folded, last: int) -> str:
        """A known unit the source prints for this number, found without the model."""
        after = folded.text[last:last + 200]
        found = re.match(_AFTER_NUMBER + r'\s*[-(]?\s*([^\s\d,;()\[\]]+)', after)
        if found:
            unit = self._known_unit(found.group(1).rstrip('.:'))
            if unit:
                return unit
        if place.cell is None:
            return ''
        row_label, header = self.labels(place.block, place.cell)
        for text in (header, row_label):
            for shown in re.findall(r'[(\[]([^)\]]+)[)\]]|,\s*(\S+)\s*$', fold(text).text):
                unit = next((self._known_unit(part) for part in shown if part), '')
                if unit:
                    return unit
        return ''

    def _unit_evidence(self, unit: str, place: _Place, folded: Folded, last: int) -> str:
        """Where the unit is printed for this number: beside it, or in its table labels."""
        wanted = units.clean(unit)
        symbol = re.escape(wanted)
        ending = (r'(?![\w/\u00b7⁰¹²³⁴⁵⁶⁷⁸⁹⁻%]|\s*/\s*[^\W\d_]|\s+per\b|\s+[^\W\d_]{1,5}⁻|'
                  r'\s*[.\u00b7*]?\s*[^\W\d_]{1,5}\s?(?:\^\s?[-⁻]?|-)\s?[1-4]\b|-[1-4]\b)')
        after = folded.text[last:last + 400]
        beside = re.match(rf'{_AFTER_NUMBER}\s*[-(]?\s*{symbol}{ending}', after)
        if beside:
            rest = re.split(r'[.;:,](?=\s|$)', after[beside.end():])[0]
            for per in re.finditer(r'(?<!once )(?<!twice )(?<!times )(?<!doses )\bper\s+(?:[\d.,]+\s*)?([^\s()]+)', rest):
                if self._known_unit(per.group(1)):
                    raise _Rejected('unit_incomplete', f'The source also prints "{per.group(0)}".')
            return 'printed with the number'
        if place.cell is None:
            return ''
        block, own = place.block, place.cell
        loose = re.compile(rf'(?<![\w/°%\u00b7⁻]){symbol}{ending}')
        strict = re.compile(rf'(?:[(\[,/]\s*|^){symbol}\s*(?:[)\],;]|$)')
        pattern = strict if len(wanted) == 1 and wanted != '%' else loose
        grid = self.grid(block)
        if any(units.clean(cell['text']) == wanted for cell in grid.rows.get(own['row'], []) if cell is not own):
            return 'printed in the same table row'
        above = [cell for cell in grid.columns.get(own['col'], [])[:6] if cell['row'] < own['row']
                 and (cell.get('header') or not re.search(r'^\W*\d', cell['text']))]
        row_label, header = self.labels(block, own)
        for text, where in [(cell['text'], 'printed in the column header') for cell in above] + [
                (header, 'printed in the column header'), (row_label, 'printed in the row label')]:
            if text and pattern.search(fold(text).text):
                return where
        for text in (header, row_label):
            for shown in re.findall(r'[(\[]([^)\]]+)[)\]]|,\s*(\S+)\s*$', text):
                other = next((part for part in shown if part), '')
                if units.parse_unit(other) is not None and units.clean(other) != wanted:
                    raise _Rejected('unit_conflict', f'The table labels print "{other}".')
        for text, where in ((block.caption, 'printed in the caption'), (block.footnotes, 'printed in the footnotes')):
            if text and pattern.search(fold(text).text):
                return where
        return ''

    def _choice(self, item: Field, raw: Dict[str, Any], cell: Cell, place: _Place, folded: Folded, start: int, end: int) -> None:
        allowed = item.allowed_values
        if item.type == 'boolean':
            extra = {entry['value'].lower(): entry['synonyms'] for entry in allowed}
            allowed = [{'value': 'yes', 'synonyms': ['true', *extra.get('yes', [])]},
                       {'value': 'no', 'synonyms': ['false', *extra.get('no', [])]}]
        claimed = raw.get('value')
        if isinstance(claimed, bool):
            claimed = 'yes' if claimed else 'no'
        claimed = str(claimed if claimed is not None else raw.get('printed') or '').strip().lower()
        chosen = next((entry for entry in allowed if claimed in (entry['value'].lower(), *(s.lower() for s in entry['synonyms']))), None)
        cell.printed = folded.text[start:end]
        if chosen is None:
            raise _Rejected('value_not_allowed', f'The model gave "{claimed[:80]}".')
        cell.value = chosen['value']
        self._set_context(cell, place, folded, start, end, numeric=False)

        def spots(entry: Dict[str, Any]) -> List[Tuple[int, int, str]]:
            result = []
            for word in (entry['value'], *entry['synonyms']):
                needle = re.escape(fold(word).text)
                for found in re.finditer(rf'(?<![\w-]){needle}(?![\w-])', folded.text[start:end], re.IGNORECASE):
                    result.append((start + found.start(), start + found.end(), word))
            return result

        mine = spots(chosen)
        others = [spot for entry in allowed if entry is not chosen for spot in spots(entry)
                  if not any(spot[0] >= own[0] and spot[1] <= own[1] for own in mine)]
        if not mine or others or not all(self._choice_is_plain(item, place, folded, spot) for spot in mine):
            raise _Rejected('mapping_not_verifiable')
        cell.value_start, cell.value_end = folded.original_span(mine[0][0], mine[0][1])
        cell.checks.append('allowed_value_in_source' if mine[0][2] == chosen['value'] else f'synonym_in_source: {mine[0][2]}')

    def _choice_is_plain(self, item: Field, place: _Place, folded: Folded, spot: Tuple[int, int, str]) -> bool:
        """Whether the words say that the value applies: an answer on its own, or a clause without negation or doubt."""
        first, last, word = spot
        before, after = folded.text[:first], folded.text[last:]
        if item.type == 'boolean' and word.lower() in ('yes', 'no', 'true', 'false'):
            # "no" in "no difference" is not an answer to a yes/no question.
            alone = not re.search(r'\w', re.sub(r'[⁰¹²³⁴⁵⁶⁷⁸⁹]', '', before + after))
            labelled = re.search(r'\w\s*[:=]\s*$', before) and re.match(r'\s*(?:[.,;)]|$)', after)
            return (place.cell is not None and alone) or bool(labelled)
        before, after = self._around(place, folded, first, last)
        if place.cell is not None and any(cell is not place.cell and cell['text'].strip() and _NO_ANSWER_CELL.match(cell['text'])
                 for cell in self.grid(place.block).rows.get(place.cell['row'], [])):
            return False  # a label such as "Randomised" with "No" beside it
        clause = f'{_CLAUSE.split(before)[-1]} \x00 {_CLAUSE.split(after)[0]}'
        return not (_NEGATION.search(clause) or _DOUBT.search(clause))

    def _plain_text(self, raw: Dict[str, Any], cell: Cell, place: _Place, folded: Folded, start: int, end: int) -> Tuple[int, int]:
        """Span of the value inside the quote."""
        if (place.cell or {}).get('flag') == 'error_value':
            raise _Rejected('error_value')
        printed = fold(str(raw.get('printed') or raw.get('value') or '')).text
        if not printed or printed == folded.text[start:end]:
            return start, end
        offsets = find_all(printed, folded.text[start:end])
        if not offsets:
            raise _Rejected('printed_not_in_source')
        return start + offsets[0], start + offsets[0] + len(printed)

    def _date(self, cell: Cell) -> None:
        cell.value = parse_date(cell.printed)

    # -- one cell ----------------------------------------------------------

    def cell(self, item: Field, raw: Any) -> Cell:
        cell = Cell(field=item.name, status=UNVERIFIED)
        if raw is None or (isinstance(raw, dict) and not any(
                raw.get(key) not in (None, '') for key in ('source', 'printed', 'value'))):
            cell.status, cell.reason, cell.reason_text = NOT_FOUND, 'not_found', REASONS['not_found']
            return cell
        try:
            if not isinstance(raw, dict):
                raise _Rejected('invalid_cell')
            source = str(raw.get('source') or '')
            cell.source_string = re.sub(r'\s+', ' ', source).strip()[:1000]
            cell.printed = str(raw.get('printed') or '')[:300]
            if item.type in ('category', 'boolean'):
                # Keep what the model chose, so a rejected choice can be read.
                cell.value = str(raw.get('value') if raw.get('value') is not None else '')[:200]
            if not cell.source_string:
                raise _Rejected('no_source')
            place, folded, start, end = self._locate(source, str(raw.get('block') or ''), cell)
            for key, value in self._location(place).items():
                setattr(cell, key, value)
            cell.char_start, cell.char_end = folded.original_span(start, end)
            cell.source_string = shown(place.text, folded, start, end)[:1000]
            cell.checks.append('string_in_source')
            note = (place.cell or {}).get('note')
            if note:
                cell.notes.append(note)
            if (place.cell or {}).get('flag') == 'date_like_text':
                cell.notes.append('looks like a date; it may be a damaged gene symbol')
            if item.type in NUMERIC:
                self._number(item, raw, cell, place, folded, start, end)
            elif item.type in ('category', 'boolean'):
                self._choice(item, raw, cell, place, folded, start, end)
            else:
                first, last = self._plain_text(raw, cell, place, folded, start, end)
                cell.value_start, cell.value_end = folded.original_span(first, last)
                cell.printed = shown(place.text, folded, first, last)
                self._set_context(cell, place, folded, first, last, numeric=False)
                if item.type == 'date':
                    self._date(cell)
                else:
                    cell.value = cell.printed
            cell.status = VERIFIED
        except _Rejected as exc:
            cell.reason = exc.reason
            cell.reason_text = ' '.join(part for part in (REASONS[exc.reason], exc.detail) if part)
        return cell

    # -- rows --------------------------------------------------------------

    def row(self, raw: Dict[str, Any], part: int = 0) -> Row:
        cells = raw.get('cells') if isinstance(raw.get('cells'), dict) else {}
        row = Row(part=part, cells={item.name: self.cell(item, cells.get(item.name)) for item in self.schema.fields})
        self._check_coherence(row)
        return row

    def _check_coherence(self, row: Row) -> None:
        tables: Dict[str, List[Cell]] = {}
        located = [cell for cell in row.cells.values() if cell.status == VERIFIED]
        for cell in located:
            if cell.part == 'cell':
                tables.setdefault(cell.block_id, []).append(cell)
        for block_id, cells in tables.items():
            if len(cells) < 2:
                continue
            grid = self.grid(self.blocks[block_id])
            spans = [grid.at[(cell.row, cell.col)] for cell in cells]
            in_row = any(all(self._covers(item, 'row', index) for item in spans) for index in {item['row'] for item in spans})
            in_column = any(all(self._covers(item, 'col', index) for item in spans) for index in {item['col'] for item in spans})
            if not (in_row or in_column):
                row.warnings.append('cells of this row come from different rows of the same table')
                for cell in cells:
                    reject(cell, 'mixed_table_rows')
        places = {(cell.file_id, cell.block_id if cell.part != 'text' else '', cell.section) for cell in located}
        if len(places) > 1:
            row.warnings.append('cells of this row come from different tables, sections or files')

    def rows(self, raw_rows: Iterable[Tuple[int, Dict[str, Any]]], paper_id: str,
             before_row: Callable[[], None] = lambda: None) -> List[Row]:
        """Check, join and number the rows of one paper. *raw_rows* are ``(part, row)`` pairs.

        *before_row* is called before each row and may raise to end the work.
        """
        checked = []
        for part, raw in raw_rows:
            before_row()
            checked.append(self.row(raw, part))
        rows, self.repeats_dropped, self.rows_joined = join_rows(checked, self.schema)
        for number, row in enumerate(rows, start=1):
            row.row_id = f'{paper_id}-r{number:04d}'
            keys = [row.cells[item.name] for item in self.schema.keys()]
            if any(cell.status != VERIFIED for cell in keys):
                row.held = True
                row.warnings.append(REASONS['key_not_verified'])
                for cell in row.cells.values():
                    if cell.status == VERIFIED:
                        reject(cell, 'key_not_verified')
        return rows


def reject(cell: Cell, reason: str, status: str = UNVERIFIED) -> None:
    cell.status, cell.reason, cell.reason_text = status, reason, REASONS[reason]


def shown(text: str, folded: Folded, start: int, end: int) -> str:
    """The document's own characters for a folded span, on one line."""
    parts: List[str] = []
    previous = None
    for index in range(start, end):
        span = (folded.starts[index], folded.ends[index])
        if span == previous and folded.text[index] == ' ':
            continue
        original = text[span[0]:span[1]]
        if span == previous:
            parts.append(folded.text[index])
        elif original.isspace() or folded.text[index] == ' ':
            parts.append(' ')
        elif len(original) == 1 and fold(original).text != original and len(fold(original).text) > 1:
            parts.append(folded.text[index])
        else:
            parts.append(original if folded.text[index] != '-' or len(original) == 1 else '-')
        previous = span
    return ''.join(parts)


def _key(row: Row, schema: Schema) -> Optional[Tuple[str, ...]]:
    keys = schema.keys()
    if not keys:
        return () if schema.one_row_per_paper else None
    values = []
    for item in keys:
        cell = row.cells[item.name]
        if cell.status != VERIFIED:
            return None
        values.append(fold(cell.display()).text.lower())
    return tuple(values)


def _signature(row: Row) -> Tuple[Any, ...]:
    return tuple((name, cell.status, cell.display(), cell.block_id, cell.part, cell.row, cell.col, cell.char_start,
                  cell.source_string, cell.printed, cell.reason) for name, cell in sorted(row.cells.items()))


def _place_of(cell: Cell) -> Dict[str, Any]:
    return {key: getattr(cell, key) for key in ('block_id', 'page', 'section', 'table_label', 'sheet', 'address',
                                                'file_name', 'source_string')}


def join_rows(rows: List[Row], schema: Schema) -> Tuple[List[Row], int, int]:
    """Join rows found in different parts of a long paper.

    Returns the rows, how many exact repeats were dropped and how many rows
    were joined. Only a row that an earlier part gave in the same words from
    the same places is a repeat. Rows from different
    parts with the same verified key are joined when no field disagrees; each
    value keeps its own source. When a field disagrees, both rows are kept and
    the values are marked as conflicting.
    """
    result: List[Row] = []
    seen: Dict[Tuple[Any, ...], set] = {}
    repeats = joined = 0
    by_key: Dict[Tuple[str, ...], List[Row]] = {}
    for row in rows:
        signature = _signature(row)
        parts = seen.setdefault(signature, set())
        if parts - {row.part} and any(cell.block_id for cell in row.cells.values()):
            repeats += 1
            continue
        parts.add(row.part)
        key = _key(row, schema)
        others = by_key.get(key, []) if key is not None else []
        target = next((other for other in others if other.part != row.part and not _disagreements(other, row)), None)
        if target is not None:
            for name, cell in row.cells.items():
                current = target.cells[name]
                # A conflict stays a conflict, also when a later part repeats one of its values.
                if current.status in (VERIFIED, CONFLICT) and cell.status == VERIFIED:
                    if (current.block_id, current.char_start) != (cell.block_id, cell.char_start):
                        current.also_found.append(_place_of(cell))
                elif cell.status == VERIFIED or (current.status == NOT_FOUND and cell.status != NOT_FOUND):
                    target.cells[name] = cell
            if 'joined from different parts of the paper' not in target.warnings:
                target.warnings.append('joined from different parts of the paper')
            joined += 1
            continue
        for other in others:
            clashing = _disagreements(other, row)
            for name in clashing:
                reject(other.cells[name], 'conflict', CONFLICT)
                reject(row.cells[name], 'conflict', CONFLICT)
            for either in (other, row):
                if REASONS['duplicate_key'] not in either.warnings:
                    either.warnings.append(REASONS['duplicate_key'])
        if key is not None:
            by_key.setdefault(key, []).append(row)
        result.append(row)
    return result, repeats, joined


def _disagreements(left: Row, right: Row) -> List[str]:
    return [name for name, cell in left.cells.items()
            if cell.status in (VERIFIED, CONFLICT) and right.cells[name].status == VERIFIED
            and fold(cell.display()).text != fold(right.cells[name].display()).text]


_MONTHS = {name: number for number, names in enumerate((
    'jan january', 'feb february', 'mar march', 'apr april', 'may', 'jun june', 'jul july', 'aug august',
    'sep sept september', 'oct october', 'nov november', 'dec december'), start=1) for name in names.split()}


def parse_date(text: str) -> str:
    """ISO date at the precision printed; raises for a date that can be read two ways."""
    import datetime

    value = fold(text).text.strip().rstrip('.').replace(',', ' ')
    value = re.sub(r'\s+', ' ', value)

    def build(year: str, month: int, day: int = 0) -> str:
        try:
            datetime.date(int(year), month, day or 1)
        except ValueError as exc:
            raise _Rejected('not_a_date') from exc
        return f'{int(year):04d}-{month:02d}' + (f'-{day:02d}' if day else '')

    found = re.fullmatch(r'(\d{4})(?:-(\d{1,2})(?:-(\d{1,2}))?)?', value)
    if found:
        year, month, day = found.groups()
        if not month:
            if not 1000 <= int(year) <= 2999:
                raise _Rejected('not_a_date')
            return year
        return build(year, int(month), int(day or 0))
    found = re.fullmatch(r'(?:(\d{1,2})(?:st|nd|rd|th)? )?([A-Za-z]+)\.? (?:(\d{1,2})(?:st|nd|rd|th)? )?(\d{4})', value)
    if found and found.group(2).lower() in _MONTHS and not (found.group(1) and found.group(3)):
        return build(found.group(4), _MONTHS[found.group(2).lower()], int(found.group(1) or found.group(3) or 0))
    found = re.fullmatch(r'(\d{1,2})[/.-](\d{1,2})[/.-](\d{4})', value)
    if found:
        first, second = int(found.group(1)), int(found.group(2))
        if first == second or first > 12 >= second:
            return build(found.group(3), second, first)
        if second > 12 >= first:
            return build(found.group(3), first, second)
        raise _Rejected('ambiguous_date')
    raise _Rejected('not_a_date')


def count_statuses(rows: Iterable[Dict[str, Any]]) -> Dict[str, int]:
    """Cells per status over stored rows."""
    counts = Counter(cell['status'] for row in rows for cell in row['cells'].values())
    return {status: counts.get(status, 0) for status in STATUS_LABELS}
