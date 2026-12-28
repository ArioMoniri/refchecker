"""Text, geometry and sentences of a document (deterministic, no model).

One reader serves the manuscript and the cited works. For a PDF every
character keeps its page and box, so a sentence can be highlighted exactly
where it was read. Raised small digits become Unicode superscripts, because a
plain text layer prints a superscript citation "12" as part of the sentence.

Offsets always refer to ``Document.text``: line breaks are joined, words broken
over a line are rejoined, running headers and page numbers are dropped, and
paragraphs are separated by a blank line.
"""

from __future__ import annotations

import hashlib
import importlib.util
import logging
import re
import statistics
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .quotes import LONE_SURROGATE

logger = logging.getLogger(__name__)

Box = Tuple[int, float, float, float, float]  # page (1-based), x0, y0, x1, y1 as page fractions

_TO_SUPERSCRIPT = str.maketrans('0123456789-\u2013\u2012\u2212', '\u2070\u00b9\u00b2\u00b3\u2074\u2075\u2076\u2077\u2078\u2079\u2013\u2013\u2013\u2013')
_SUPERSCRIPT_SPAN = re.compile(r'^[\s\d,;\-\u2010-\u2015\u2212]*\d[\s\d,;\-\u2010-\u2015\u2212]*$')

_BIB_HEADING = re.compile(
    r'^\s*(?:\d{1,2}\.?\s+|[IVX]+\.\s+)?(?:references(?:\s+and\s+notes)?|bibliography|literature\s+cited|cited\s+literature|'
    r'works\s+cited|reference\s+list|literature)\s*[:.]?\s*$', re.I)
_AFTER_BIB_HEADING = re.compile(
    r'^\s*(?:[A-Z]\.?\s+)?(?:appendix|appendices|supplementary\s+(?:material|information|methods|appendix)|'
    r'online\s+methods|extended\s+data)\b.{0,60}$', re.I)
_FRONT_END = re.compile(
    r'^\s*(?:\d{1,2}\.?\s+)?(?:abstract|summary|introduction|background|objectives?|purpose)\b\s*[:.\u2014-]?', re.I)
SECTION_NAMES = (
    'abstract|summary|introduction|background|related work|literature review|objectives?|aims?|purpose|'
    'materials and methods|patients and methods|methods|methodology|study design|participants|statistical analysis|'
    'experiments?|experimental setup|results|findings|results and discussion|discussion|limitations|strengths and limitations|'
    'conclusions?|discussion and conclusions?|acknowledge?ments|funding|references|appendix'
)
_SECTION = re.compile(r'^\s*(?:(?:\d{1,2}(?:\.\d{1,2}){0,3}|[IVX]+|[A-Z])\.?\s+)?(?:%s)\s*[:.]?\s*$' % SECTION_NAMES, re.I)
_NUMBERED_HEADING = re.compile(r'^\s*\d{1,2}(?:\.\d{1,2}){0,3}\.?\s+[A-Z][^.!?]{2,70}$')
_CAPTION = re.compile(
    r'^\s*(?i:(?:supplementary\s+|extended\s+data\s+|online\s+)?(?:table|tab|figure|fig|scheme|box|algorithm))\.?\s*'
    r'[A-Z]?\d+[A-Za-z]?\s*(?:[.:|\u2014\u2013]|\s(?=[A-Z][a-z]))')
_CAPTION_START = re.compile(r'^\s*(?:supplementary\s+|extended\s+data\s+|online\s+)?(?:Table|TABLE|Tab\.|Figure|FIGURE|Fig\.?|FIG\.?|Scheme|Box|Algorithm)')
_ENTRY_START = re.compile(r'^\s*(?:\[(\d{1,3})\]|\((\d{1,3})\)|(\d{1,3})[.)])\s*(?=\S)')
_REFERENCE_LIKE = re.compile(r'(?:\b(?:19|20)\d{2}[a-z]?\b.*[,.;:])|\bdoi\b|\bet al\b|arxiv', re.I)
_MARKERS = re.compile(r'\[[\d,;\s\u2013-]+\]')


MAX_PDF_PAGES = 500
MAX_PDF_SECONDS = 120
PDF_INSTALL = 'pip install "academic-refchecker[claims]"'


class TooManyPages(ValueError):
    pass


class PdfReaderMissing(ValueError):
    """PyMuPDF is an optional dependency; its absence says nothing about the file."""

    def __init__(self) -> None:
        super().__init__(f'Reading PDFs for the citation check needs PyMuPDF, which is not installed. Run: {PDF_INSTALL}')


def pdf_reader_available() -> bool:
    return any(importlib.util.find_spec(name) is not None for name in ('pymupdf', 'fitz'))


@dataclass
class _Line:
    text: str
    boxes: List[Optional[Box]]
    block: int
    page: Optional[int] = None
    top: float = 0.0
    bottom: float = 0.0


@dataclass
class Sentence:
    id: str
    text: str
    start: int
    end: int
    paragraph: int
    page: Optional[int] = None
    before: str = ''
    after: str = ''


@dataclass
class Document:
    text: str
    kind: str                                   # 'pdf' | 'text' | 'latex'
    boxes: Optional[List[Optional[Box]]] = None
    pages: Optional[int] = None
    body_start: int = 0                         # end of the title page matter
    sections: List[Tuple[int, str]] = field(default_factory=list)
    entries: List[Tuple[int, str]] = field(default_factory=list)   # numbered reference entries as printed
    reference_text: str = ''
    after_references: str = ''
    excluded: List[str] = field(default_factory=list)              # captions and table rows
    warnings: List[str] = field(default_factory=list)
    _spans: Optional[List[Tuple[int, int, int]]] = field(default=None, repr=False, compare=False)

    @property
    def spans(self) -> List[Tuple[int, int, int]]:
        """``sentence_spans`` of the text, read once."""
        if self._spans is None:
            self._spans = sentence_spans(self.text)
        return self._spans

    @property
    def sha256(self) -> str:
        return hashlib.sha256(self.text.encode('utf-8', 'replace')).hexdigest()

    def page_at(self, start: int, end: int) -> Optional[int]:
        if not self.boxes:
            return None
        for box in self.boxes[start:end]:
            if box:
                return box[0]
        return None

    def rects(self, start: int, end: int) -> List[Dict[str, Any]]:
        """Highlight boxes for a span, one per printed line."""
        if not self.boxes:
            return []
        rows: List[List[float]] = []
        for box in self.boxes[start:end]:
            if not box:
                continue
            page, x0, y0, x1, y1 = box
            last = rows[-1] if rows else None
            if last and last[0] == page and min(last[4], y1) - max(last[2], y0) > 0.4 * min(last[4] - last[2], y1 - y0) \
                    and x0 >= last[1] - 0.005 and x0 - last[3] < 0.08:
                last[2], last[3], last[4] = min(last[2], y0), max(last[3], x1), max(last[4], y1)
            else:
                rows.append([page, x0, y0, x1, y1])
        return [{'page': int(row[0]), 'x0': round(row[1], 5), 'y0': round(row[2], 5),
                 'x1': round(row[3], 5), 'y1': round(row[4], 5)} for row in rows]


# ---------------------------------------------------------------------------
# PDF
# ---------------------------------------------------------------------------

def _pdf_lines(data: bytes) -> Tuple[List[_Line], int]:
    try:
        import pymupdf as fitz
    except ImportError:
        try:
            import fitz  # older PyMuPDF
        except ImportError:
            raise PdfReaderMissing() from None
    lines: List[_Line] = []
    block_id = 0
    with fitz.open(stream=data, filetype='pdf') as pdf:
        pages = pdf.page_count
        if pages > MAX_PDF_PAGES:
            raise TooManyPages(f'The PDF has {pages} pages. The citation check reads at most {MAX_PDF_PAGES}.')
        deadline = time.monotonic() + MAX_PDF_SECONDS
        for number, page in enumerate(pdf, 1):
            if time.monotonic() > deadline:
                raise TooManyPages(f'Reading the PDF took longer than {MAX_PDF_SECONDS} seconds, so it was stopped.')
            width, height = page.rect.width or 1.0, page.rect.height or 1.0
            matrix = page.rotation_matrix
            rows: List[Dict[str, Any]] = []
            for block in page.get_text('rawdict').get('blocks', []):
                if block.get('type') != 0:
                    continue
                block_id += 1
                for line in block.get('lines', []):
                    chars = []
                    for span in line.get('spans', []):
                        for char in span.get('chars', []):
                            rect = fitz.Rect(char['bbox']) * matrix
                            chars.append({
                                'c': char['c'], 'box': rect, 'y': char['origin'][1], 'size': span['size'],
                                'super': bool(span.get('flags', 0) & 1), 'span': id(span),
                            })
                    if not any(char['c'].strip() for char in chars):
                        continue
                    row = {
                        'chars': chars, 'block': block_id,
                        'x0': min(c['box'].x0 for c in chars), 'x1': max(c['box'].x1 for c in chars),
                        'y0': min(c['box'].y0 for c in chars), 'y1': max(c['box'].y1 for c in chars),
                    }
                    last = rows[-1] if rows else None
                    if last and _same_printed_line(last, row):
                        gap = row['x0'] - last['x1']
                        size = max(chars[0]['size'], last['chars'][-1]['size'])
                        if gap > 0.12 * size and last['chars'][-1]['c'].strip() and chars[0]['c'].strip():
                            last['chars'].append({**chars[0], 'c': ' ', 'box': None})
                        last['chars'].extend(chars)
                        last['x1'] = max(last['x1'], row['x1'])
                        last['y0'], last['y1'] = min(last['y0'], row['y0']), max(last['y1'], row['y1'])
                        continue
                    rows.append(row)
            for row in rows:
                text, boxes = _render_row(row['chars'], number, width, height)
                if text.strip():
                    lines.append(_Line(text, boxes, row['block'], number, row['y0'] / height, row['y1'] / height))
    return lines, pages


def _same_printed_line(left: Dict[str, Any], right: Dict[str, Any]) -> bool:
    """A raised number and the words around it, stored as separate lines."""
    size = max(char['size'] for char in left['chars'])
    gap = right['x0'] - left['x1']
    if gap < -0.3 * size or gap > (3.0 if left['block'] == right['block'] else 0.9) * size:
        return False
    overlap = min(left['y1'], right['y1']) - max(left['y0'], right['y0'])
    return overlap > 0.45 * min(left['y1'] - left['y0'], right['y1'] - right['y0'])


def _render_row(chars: List[Dict[str, Any]], page: int, width: float, height: float) -> Tuple[str, List[Optional[Box]]]:
    visible = [char for char in chars if char['c'].strip() and char['box'] is not None]
    body = [char for char in visible if not char['c'].isdigit()] or visible
    size = statistics.median(char['size'] for char in body)
    baseline = statistics.median(char['y'] for char in body if char['size'] >= 0.9 * size)
    out: List[str] = []
    boxes: List[Optional[Box]] = []
    index = 0
    while index < len(chars):
        stop = index
        while stop < len(chars) and chars[stop]['span'] == chars[index]['span'] and chars[stop]['box'] is not None:
            stop += 1
        stop = max(stop, index + 1)
        span = chars[index:stop]
        raw = ''.join(char['c'] for char in span)
        first = span[0]
        raised = first['box'] is not None and (
            first['super'] or (first['size'] <= 0.75 * size and baseline - first['y'] >= 0.15 * size))
        if raised and _SUPERSCRIPT_SPAN.match(raw):
            for char in span:
                if char['c'].strip():
                    out.append(char['c'].translate(_TO_SUPERSCRIPT))
                    boxes.append(_fraction(char['box'], page, width, height))
        else:
            for char in span:
                out.append(char['c'])
                boxes.append(_fraction(char['box'], page, width, height))
        index = stop
    return ''.join(out), boxes


def _fraction(rect: Any, page: int, width: float, height: float) -> Optional[Box]:
    if rect is None:
        return None
    return (page, rect.x0 / width, rect.y0 / height, rect.x1 / width, rect.y1 / height)


def _drop_furniture(lines: List[_Line]) -> List[_Line]:
    """Remove running headers, footers and page numbers."""
    def key(line: _Line) -> str:
        return re.sub(r'\d+', '#', re.sub(r'\s+', ' ', line.text).strip().lower())

    seen: Dict[str, set] = {}
    margin = [line for line in lines if line.page and (line.top < 0.09 or line.bottom > 0.91)]
    for line in margin:
        seen.setdefault(key(line), set()).add(line.page)
    margin_ids = {id(line) for line in margin}
    kept = []
    for line in lines:
        if id(line) in margin_ids:
            name = key(line)
            if len(seen[name]) >= 3 or re.fullmatch(r'(?:page\s+)?#(?:\s*(?:of|/)\s*#)?', name):
                continue
        kept.append(line)
    return kept


# ---------------------------------------------------------------------------
# Plain text and LaTeX
# ---------------------------------------------------------------------------

def _text_lines(text: str) -> List[_Line]:
    lines: List[_Line] = []
    block = 0
    for raw in text.replace('\r\n', '\n').replace('\r', '\n').replace('\f', '\n\n').split('\n'):
        if not raw.strip():
            block += 1
            continue
        heading = bool(_SECTION.match(raw) or _BIB_HEADING.match(raw) or _NUMBERED_HEADING.match(raw))
        if heading:
            block += 1
        lines.append(_Line(raw.strip(), [], block))
        if heading:
            block += 1
    return lines


_LATEX_ENVIRONMENTS = ('figure', 'table', 'equation', 'align', 'gather', 'multline', 'eqnarray', 'displaymath',
                       'tabular', 'lstlisting', 'verbatim', 'algorithm', 'tikzpicture', 'thebibliography')
_CITE = re.compile(r'\\(?:[Cc]ite(?:p|t|alp|alt|author|year|num|yearpar)?|parencite|textcite|autocite|supercite|footcite)\*?'
                   r'(?:\s{0,9}\[[^\]]{0,300}\]){0,2}\s{0,9}\{([^}]{0,2000})\}')


def is_latex(text: str) -> bool:
    return bool(re.search(r'\\(?:documentclass|begin\{document\}|section\*?\{)', text or ''))


def _cut_blocks(text: str, opening: str, closing: str, filler: str) -> str:
    """Replace every ``opening ... closing`` (plain strings). One pass, whatever the text holds."""
    pieces, position = [], 0
    while True:
        start = text.find(opening, position)
        end = text.find(closing, start + len(opening)) if start >= 0 else -1
        if end < 0:
            return ''.join(pieces) + text[position:]
        pieces += [text[position:start], filler]
        position = end + len(closing)


def _latex_to_text(source: str) -> str:
    """Prose of a LaTeX file with ``\\cite{a,b}`` written as ``[@a; @b]``."""
    text = re.sub(r'(?<!\\)%.*', '', source)
    match = re.search(r'\\begin\{document\}', text)
    if match:
        text = text[match.end():]
    text = re.split(r'\\end\{document\}', text)[0]
    for name in _LATEX_ENVIRONMENTS:
        for form in (name, name + '*'):
            text = _cut_blocks(text, '\\begin{%s}' % form, '\\end{%s}' % form, '\n\n')
    text = _cut_blocks(_cut_blocks(text, '\\[', '\\]', ' '), '$$', '$$', ' ')
    text = _CITE.sub(lambda m: '[' + '; '.join('@' + key.strip() for key in m.group(1).split(',') if key.strip()) + ']', text)
    text = re.sub(r'\\(?:sub)*section\*?\{([^}]{0,500})\}|\\paragraph\*?\{([^}]{0,500})\}',
                  lambda m: '\n\n%s\n\n' % (m.group(1) or m.group(2) or ''), text)
    text = re.sub(r'\\(?:label|ref|eqref|autoref|cref|Cref|vspace|hspace|includegraphics|bibliography|bibliographystyle|'
                  r'footnote|thanks|input|include|usepackage)\*?(?:\[[^\]]*\])?\{[^{}]*\}', ' ', text)
    for _ in range(3):
        text = re.sub(r'\\[a-zA-Z]+\*?\{([^{}]*)\}', r'\1', text)
    text = re.sub(r'\\([%&_#$])', r'\1', text)
    text = re.sub(r'\\[a-zA-Z]+\*?', ' ', text)
    text = text.replace('~', ' ').replace('``', '"').replace("''", '"').replace('---', '\u2014').replace('--', '\u2013')
    return re.sub(r'[{}$]', '', text)


# ---------------------------------------------------------------------------
# Assembly
# ---------------------------------------------------------------------------

def _bibliography_start(lines: Sequence[_Line]) -> Tuple[Optional[int], bool]:
    """Index of the reference list, and whether a heading introduced it."""
    first = int(0.3 * len(lines))
    for index in range(len(lines) - 1, first - 1, -1):
        if _BIB_HEADING.match(lines[index].text):
            following = lines[index + 1:index + 41]
            if sum(1 for line in following if _REFERENCE_LIKE.search(line.text)) >= min(3, max(1, len(following))):
                return index, True
    # No heading: a run of entries numbered 1, 2, 3 that look like references.
    for index in range(first, len(lines)):
        match = _ENTRY_START.match(lines[index].text)
        if not match or int(next(group for group in match.groups() if group)) != 1:
            continue
        expected, hits = 1, 0
        for line in lines[index:index + 40]:
            entry = _ENTRY_START.match(line.text)
            if entry and int(next(group for group in entry.groups() if group)) == expected:
                expected += 1
            if _REFERENCE_LIKE.search(line.text):
                hits += 1
        if expected > 3 and hits >= 3:
            return index, False
    return None, False


def _table_rows(block: Sequence[_Line]) -> List[bool]:
    """Which lines of a block are table rows.

    One line of prose can hold many numbers ("0.5 (0.3 to 0.9) and"), so inside
    a longer block a line counts only next to another one of its kind.
    """
    if len(block) == 1:
        return [_is_table_row(block[0].text, 2)]
    like = [_is_table_row(line.text, 4) for line in block]
    return [own and (index > 0 and like[index - 1] or index + 1 < len(like) and like[index + 1])
            for index, own in enumerate(like)]


def _is_table_row(text: str, least: int) -> bool:
    text = _MARKERS.sub(' ', text)
    numbers = re.findall(r'(?<![A-Za-z])[<>\u2264\u2265]?-?\d+(?:[.,]\d+)*%?', text)
    words = re.findall(r'[A-Za-z]{2,}', text)
    return len(numbers) >= least and len(numbers) > len(words)


def _numbered_entries(lines: Sequence[_Line]) -> List[Tuple[int, str]]:
    entries: List[Tuple[int, List[str]]] = []
    for line in lines:
        match = _ENTRY_START.match(line.text)
        number = int(next(group for group in match.groups() if group)) if match else None
        expected = entries[-1][0] + 1 if entries else 1
        if number is not None and number == expected:
            entries.append((number, [line.text[match.end():]]))
        elif entries:
            entries[-1][1].append(line.text)
    return [(number, ' '.join(parts)) for number, parts in entries] if len(entries) >= 2 else []


def _assemble(lines: List[_Line], kind: str, pages: Optional[int], has_boxes: bool) -> Document:
    warnings: List[str] = []
    start, heading = _bibliography_start(lines)
    tail: List[_Line] = []
    if start is None:
        body = lines
        if lines and kind != 'latex':
            warnings.append('reference_list_not_found')
    else:
        body, tail = lines[:start], lines[start + (1 if heading else 0):]
    after: List[_Line] = []
    for index, line in enumerate(tail):
        if _AFTER_BIB_HEADING.match(line.text) and not _REFERENCE_LIKE.search(line.text):
            tail, after = tail[:index], tail[index + 1:]
            break

    # Blocks -> paragraphs.
    blocks: List[List[_Line]] = []
    for line in body:
        if blocks and blocks[-1][-1].block == line.block and not _SECTION.match(line.text) \
                and not _SECTION.match(blocks[-1][-1].text):
            blocks[-1].append(line)
        else:
            blocks.append([line])

    out: List[str] = []
    boxes: List[Optional[Box]] = []
    sections: List[Tuple[int, str]] = []
    excluded: List[str] = []
    body_start: Optional[int] = None
    previous_open = False      # the paragraph so far does not end a sentence

    def put(text: str, char_boxes: Sequence[Optional[Box]]) -> None:
        out.append(text)
        if has_boxes:
            boxes.extend(char_boxes)

    length = 0
    for block in blocks:
        first_text = block[0].text.strip()
        if _CAPTION_START.match(first_text) and _CAPTION.match(first_text):
            excluded.append(' '.join(line.text.strip() for line in block))
            continue
        in_table = _table_rows(block)
        rows = [line for line, table in zip(block, in_table) if not table]
        excluded.extend(line.text for line, table in zip(block, in_table) if table)
        if not rows:
            continue
        joined = ' '.join(line.text.strip() for line in rows)
        is_heading = len(rows) <= 2 and bool(_SECTION.match(joined) or _NUMBERED_HEADING.match(joined))
        if body_start is None and _FRONT_END.match(first_text):
            body_start = length
        if length:
            begins_lower = first_text[:1].islower()
            if previous_open and not is_heading and (begins_lower or (first_text[:1] in '([' and len(joined) > 40)):
                # The sentence runs on in the next column or page.
                tail_text = out[-1]
                if tail_text.endswith('-') and len(tail_text) > 1 and tail_text[-2].isalpha() and begins_lower:
                    out[-1] = tail_text[:-1]
                    length -= 1
                    if has_boxes:
                        boxes.pop()
                else:
                    put(' ', [None])
                    length += 1
            else:
                put('\n\n', [None, None])
                length += 2
        if is_heading:
            sections.append((length, re.sub(r'^\s*[\dIVX.]+\s+', '', joined).strip(' :.').lower()))
        written = 0
        for position, line in enumerate(rows):
            raw, line_boxes = line.text, list(line.boxes)
            lead = len(raw) - len(raw.lstrip())
            raw = raw.strip()
            line_boxes = line_boxes[lead:lead + len(raw)]
            if position:
                previous = out[-1]
                if previous.endswith(('-', '\u2010', '\u00ad')) and len(previous) > 1 and previous[-2].isalpha() \
                        and raw[:1].islower():
                    out[-1] = previous[:-1]
                    length -= 1
                    written -= 1
                    if has_boxes:
                        boxes.pop()
                else:
                    put(' ', [None])
                    length += 1
                    written += 1
            pieces, piece_boxes = [], []
            for offset, char in enumerate(raw):
                if char.isspace():
                    if pieces and pieces[-1] == ' ':
                        continue
                    char = ' '
                pieces.append(char)
                piece_boxes.append(line_boxes[offset] if offset < len(line_boxes) else None)
            put(''.join(pieces), piece_boxes)
            length += len(pieces)
            written += len(pieces)
        previous_open = not is_heading and not re.search(r'[.!?:;]["\')\]\u201d\u2019]*[\s\d\u00b9\u00b2\u00b3\u2070-\u2079,\u2013\[\]-]*$', out[-1])

    text = LONE_SURROGATE.sub('\ufffd', ''.join(out))
    document = Document(
        text=text, kind=kind, boxes=boxes if has_boxes else None, pages=pages, sections=sections, excluded=excluded,
        body_start=body_start if body_start is not None and body_start < 0.35 * max(1, len(text)) else 0,
        entries=_numbered_entries(tail), reference_text='\n'.join(line.text for line in tail),
        after_references=' '.join(line.text for line in after), warnings=warnings,
    )
    if has_boxes and len(boxes) != len(text):  # keep highlights honest: none rather than shifted ones
        logger.warning('citation check: character boxes do not match the text; highlights are off')
        document.boxes = None
    return document


def document_from_pdf(data: bytes) -> Document:
    """Read a PDF. Raises ``ValueError`` when the file cannot be opened."""
    try:
        lines, pages = _pdf_lines(data)
    except (TooManyPages, PdfReaderMissing):
        raise
    except Exception as exc:
        raise ValueError(f'The PDF could not be read ({type(exc).__name__}).') from exc
    return _assemble(_drop_furniture(lines), 'pdf', pages, True)


def document_from_text(text: str) -> Document:
    """Read plain text, or the prose of a LaTeX file."""
    text = text or ''
    if is_latex(text):
        return _assemble(_text_lines(_latex_to_text(text)), 'latex', None, False)
    return _assemble(_text_lines(text), 'text', None, False)


def document_from_file(path: str) -> Document:
    """Read a local PDF, LaTeX or text file."""
    with open(path, 'rb') as handle:
        data = handle.read()
    if data[:1024].lstrip().startswith(b'%PDF-') or path.lower().endswith('.pdf'):
        return document_from_pdf(data)
    return document_from_text(data.decode('utf-8', 'replace'))


# ---------------------------------------------------------------------------
# Sentences
# ---------------------------------------------------------------------------

_ABBREVIATIONS = {
    'al', 'fig', 'figs', 'eq', 'eqs', 'eqn', 'ref', 'refs', 'sec', 'sect', 'tab', 'approx', 'e.g', 'i.e', 'eg', 'ie', 'cf',
    'vs', 'dr', 'prof', 'mr', 'mrs', 'ms', 'st', 'no', 'nos', 'vol', 'pp', 'ca', 'resp', 'etc', 'inc', 'ltd', 'jr', 'sr',
    'dept', 'univ', 'suppl', 'viz', 'incl', 'est', 'max', 'min', 'spp', 'sp', 'var', 'subsp', 'u.s', 'u.k', 'a.m', 'p.m',
}
_SUP = '\u2070\u00b9\u00b2\u00b3\u2074-\u2079'
_TERMINATOR = re.compile(
    r'[.!?]["\')\]\u201d\u2019]*'
    r'(?P<marks>(?:\s?\[[\d,;\s\u2010-\u2015-]+\]|[%s][%s,\u2010-\u2015]*)*)'
    r'(?=\s|$)' % (_SUP, _SUP))


_NON_SPACE = re.compile(r'\S')
_LOOSE_MARK = re.compile(r'\s\[[\d,;\s\u2010-\u2015-]+\](?=\s+["\u201c(]?[A-Z]|\s*$)')


def _next_char(text: str, position: int) -> str:
    """The next character that is not a space. Reads in place: a copy of the rest per sentence is quadratic."""
    found = _NON_SPACE.search(text, position)
    return found.group(0) if found else ''


def _is_boundary(text: str, match: 're.Match[str]') -> bool:
    if text[match.start()] != '.':
        return not _next_char(text, match.end()).islower()
    before = re.search(r'([A-Za-z](?:[A-Za-z.]*[A-Za-z])?)$', text[max(0, match.start() - 24):match.start()])
    if _next_char(text, match.end()).islower():
        return False
    word = before.group(1) if before else ''
    if word:
        if word.lower() in _ABBREVIATIONS and not match.group('marks'):
            # "et al." may end a sentence; the others practically never do.
            return False
        if len(word) == 1 and word.isupper() and word != 'I' and not match.group('marks'):
            return False
    return True


def sentence_spans(text: str, protected: Sequence[Tuple[int, int]] = ()) -> List[Tuple[int, int, int]]:
    """``(start, end, paragraph)`` of each sentence.

    A citation printed right after the full stop belongs to the sentence
    before it. Full stops inside *protected* spans (citations such as
    "(Roe et al., 2020)") never end a sentence.
    """
    spans: List[Tuple[int, int, int]] = []
    protected = sorted(protected)
    pointer = 0
    offset = 0
    for paragraph, part in enumerate(text.split('\n\n')):
        start = 0
        for match in _TERMINATOR.finditer(part):
            position = offset + match.start()
            while pointer < len(protected) and protected[pointer][1] - 1 <= position:
                pointer += 1
            if pointer < len(protected) and protected[pointer][0] <= position:
                continue
            if not _is_boundary(part, match):
                continue
            end = match.end()
            # "well. [3] The next": a lone marker before a capital closes this sentence.
            loose = _LOOSE_MARK.match(part, end)
            if loose:
                end = loose.end()
            if part[start:end].strip():
                lead = len(part[start:end]) - len(part[start:end].lstrip())
                spans.append((offset + start + lead, offset + end, paragraph))
            start = end
        rest = part[start:]
        if rest.strip():
            lead = len(rest) - len(rest.lstrip())
            spans.append((offset + start + lead, offset + start + len(rest.rstrip()), paragraph))
        offset += len(part) + 2
    return spans


def build_sentences(document: Document, protected: Sequence[Tuple[int, int]] = (), context_chars: int = 300) -> List[Sentence]:
    """All sentences with one sentence of context on each side."""
    text = document.text
    spans = sentence_spans(text, protected)
    sentences = []
    for index, (start, end, paragraph) in enumerate(spans):
        before = after = ''
        if index and spans[index - 1][2] == paragraph:
            before = text[spans[index - 1][0]:spans[index - 1][1]][-context_chars:]
        if index + 1 < len(spans) and spans[index + 1][2] == paragraph:
            after = text[spans[index + 1][0]:spans[index + 1][1]][:context_chars]
        sentences.append(Sentence(
            id=f's{index}', text=text[start:end], start=start, end=end, paragraph=paragraph,
            page=document.page_at(start, end), before=before, after=after,
        ))
    return sentences


class SentenceLocator:
    """Find sentences of one reading of a document in its PDF.

    Used when the text was read from a source file (LaTeX, Word, pasted text)
    and the viewer shows a PDF made from it. Only an exact match counts; a
    sentence that occurs a different number of times is not located.
    """

    def __init__(self, pdf: Document):
        from .quotes import normalise

        self._normalise = normalise
        self._pdf = pdf
        self._text, self._offsets = normalise(pdf.text)
        self._used: Dict[str, int] = {}

    def locate(self, text: str) -> Tuple[Optional[int], List[Dict[str, Any]]]:
        needle, _ = self._normalise(text)
        if not needle:
            return None, []
        position = -1
        for _ in range(self._used.get(needle, 0) + 1):
            position = self._text.find(needle, position + 1)
            if position < 0:
                return None, []
        self._used[needle] = self._used.get(needle, 0) + 1
        start, end = self._offsets[position], self._offsets[position + len(needle) - 1] + 1
        return self._pdf.page_at(start, end), self._pdf.rects(start, end)
