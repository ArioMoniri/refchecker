"""In-text citations and the references they point to (deterministic).

The citation style is decided by the numbering audit's detector
(:func:`refchecker.claims.numbering._detect_scheme`). When it abstains no
citation is linked. A citation that fits no reference, or more than one, is
reported as unresolved and never attached to the nearest entry.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

from . import numbering as _n
from .document import Document

STYLES = ('bracket', 'paren', 'superscript', 'alpha-key', 'author-year', 'latex-key')

_SUP_DIGITS = '\u2070\u00b9\u00b2\u00b3\u2074\u2075\u2076\u2077\u2078\u2079'
_SUPER = re.compile(
    '(?<=[^\\W_%s]|[.,;:)\\]"\'\u201d\u2019%%])[%s]+(?:\\s?[\u00b7,;\u207b\u2010-\u2015-]\\s?[%s]+)*'
    % (_SUP_DIGITS, _SUP_DIGITS, _SUP_DIGITS))
_AFTER_STOP = re.compile('([.,;:)\\]"\'\u201d\u2019%%]+)([%s][%s,\u00b7\u207b\u2010-\u2015]*)' % (_SUP_DIGITS, _SUP_DIGITS))
_UNITS = {'cm', 'mm', 'km', 'kg', 's', 'nm', 'um', '\u03bcm', '\u00b5m', 'dm', 'm', 'hz', 'ft', 'mi', 'in', 'sec', 'min', 'h'}
_CROSSREF = re.compile(
    r'(?:eqn?s?|equations?|figs?|figures?|sect?s?|sections?|tables?|appendix|appendices|chapters?|steps?|items?|lines?|'
    r'rows?|cols?|columns?|panels?|parts?|algorithms?|grades?|stages?|types?|phases?)\.?\s*$', re.I)
_INTERVAL = re.compile(r'(?:\bCI|\binterval|\brange|\bIQR|\bmedian|\bbetween|%|=)\s*[:,]?\s*$', re.I)

_PARTICLE = r"(?:(?:van|von|de|der|den|del|della|di|da|dos|du|la|le|ten|ter|al|el|bin|ibn)[\s-]+){0,3}"
# At most 40 characters, so that a long run of letters or hyphens costs no more than a name.
_SURNAME = (r"%s[A-Z\u00c0-\u00d6\u00d8-\u00de](?=[\w\u00c0-\u024f'\u2019\-]{0,39}[a-z\u00c0-\u024f])"
            r"[\w\u00c0-\u024f'\u2019\-]{1,40}") % _PARTICLE
_YEARS = r"(?:1[89]|20)\d{2}[a-z]?(?:\s*(?:,|and|&)\s*(?:(?:1[89]|20)\d{2}[a-z]?|[a-z]\b))*"
_NAMES = r"(?P<first>%s)(?P<rest>(?:\s*,\s*%s)*(?:\s*,?\s*(?:and|&|und|et|y)\s+(?!al\b)%s)?)(?P<etal>,?\s+(?:et\s+al\.?|and\s+(?:colleagues|others)))?" % (
    _SURNAME, _SURNAME, _SURNAME)
_PART = re.compile(r"^%s\s*,?\s*(?P<years>%s)(?:\s*[,:]\s*(?:pp?\.?\s*)?[\d\u2013-]+)?$" % (_NAMES, _YEARS))
_PARENTHESIS = re.compile(r'[(\[]([^()\[\]]{4,400}?)[)\]]')
_NARRATIVE = re.compile(
    r"(?<![\w'\u2019-])(?P<first>%s)(?P<second>\s+(?:and|&)\s+(?P<other>%s))?(?P<etal>\s+(?:et\s+al\.?|and\s+(?:colleagues|others)))?"
    r"(?:['\u2019]s)?\s*[(\[](?P<years>%s)(?:\s*[,:]\s*(?:pp?\.?\s*)?[\d\u2013-]+)?[)\]]" % (_SURNAME, _SURNAME, _YEARS))
_NAMED_NUMBER = re.compile(_NARRATIVE.pattern + r'\s*(?P<number>\[\d{1,3}(?:\s*[,;\u2013-]\s*\d{1,3})*\])')
_LEAD_IN = re.compile(r'^(?:(?:see|cf\.?|e\.g\.?|i\.e\.?|eg|for\s+example|reviewed\s+(?:in|by)|see\s+also|also|but\s+see|as\s+in|'
                      r'for\s+(?:a\s+)?reviews?(?:\s+see)?|adapted\s+from|data\s+from|after|in|by|from)\s*[,:]?\s+)+', re.I)
_NOT_NAMES = {
    'january', 'february', 'march', 'april', 'may', 'june', 'july', 'august', 'september', 'october', 'november', 'december',
    'jan', 'feb', 'mar', 'apr', 'jun', 'jul', 'aug', 'sep', 'sept', 'oct', 'nov', 'dec', 'spring', 'summer', 'autumn',
    'fall', 'winter', 'since', 'until', 'before', 'after', 'during', 'version', 'copyright', 'year', 'years', 'in', 'from',
    'accessed', 'updated', 'published', 'edition', 'guideline', 'guidelines', 'protocol', 'phase',
}
_LATEX_KEYS = re.compile(r'\[@[^\]]+\]')


@dataclass
class Mention:
    """One citation group as printed, e.g. ``[3, 4]`` or ``(Roe, 2020; Doe, 2021)``."""

    start: int
    end: int
    marker: str
    style: str
    refs: List[int] = field(default_factory=list)            # positions in the reference list
    unresolved: List[Dict[str, Any]] = field(default_factory=list)   # {'token', 'reason'}


@dataclass
class CitationScan:
    style: Optional[str]
    confidence: float
    abstained: bool
    reason: Optional[str]                                    # key of labels.ABSTAIN_TEXT
    mentions: List[Mention] = field(default_factory=list)
    numbering: Optional[str] = None                          # 'printed' | 'position' for numeric styles


# ---------------------------------------------------------------------------
# References
# ---------------------------------------------------------------------------

def fold(text: Any) -> str:
    decomposed = unicodedata.normalize('NFKD', str(text or ''))
    return re.sub(r'\s+', ' ', re.sub(r"[^\w\s]", ' ', ''.join(c for c in decomposed if not unicodedata.combining(c)))).strip().lower()


def cited_fields(reference: Dict[str, Any]) -> Dict[str, Any]:
    """The reference as the author wrote it, when the row still carries that."""
    original = reference.get('original_reference')
    if isinstance(original, dict) and (original.get('title') or original.get('authors')):
        return original
    return reference


def _surnames(reference: Dict[str, Any]) -> List[str]:
    """Folded last word of each author's surname, in order."""
    fields = cited_fields(reference)
    out = []
    authors = fields.get('authors')
    if isinstance(authors, str):
        authors = re.split(r';|\band\b|&', authors)
    for author in authors or []:
        if isinstance(author, dict):
            author = author.get('name') or ''
        author = str(author).strip()
        if not author or re.fullmatch(r'et\.?\s*al\.?', author, re.I):
            continue
        if ',' in author:
            surname = author.split(',')[0]
        else:
            words = [word for word in author.split() if not re.fullmatch(r"(?:[A-Z]\.?-?){1,3}|Jr\.?|Sr\.?|I{2,3}", word)]
            surname = words[-1] if words else author.split()[0]
        folded = fold(surname).split()
        if folded:
            out.append(folded[-1])
    return out


def _last_name(name: str) -> str:
    """Folded last word of a cited name, without a possessive "s"."""
    return (fold(re.sub(r"['\u2019]s$", '', name.strip())).split() or [''])[-1]


def _authors_complete(reference: Dict[str, Any]) -> bool:
    """The entry lists every author, as far as the entry shows."""
    fields = cited_fields(reference)
    authors = fields.get('authors')
    if not isinstance(authors, (list, tuple)) or not authors:
        return False
    names = ' '.join(str(author.get('name') if isinstance(author, dict) else author) for author in authors)
    return not re.search(r'\bet\.?\s*al\b|\bothers\b', f"{names} {fields.get('raw_text') or ''}", re.I)


def _year(reference: Dict[str, Any]) -> Tuple[str, str]:
    """``(year, suffix)`` as cited."""
    fields = cited_fields(reference)
    match = re.search(r'((?:1[89]|20)\d{2})([a-z]?)\b', str(fields.get('year') or ''))
    if not match:
        return '', ''
    year, suffix = match.group(1), match.group(2)
    if not suffix:
        raw = str(fields.get('raw_text') or fields.get('bibitem_label') or '')
        found = re.search(re.escape(year) + r'([a-z])\b', raw)
        suffix = found.group(1) if found else ''
    return year, suffix


def printed_numbers(document: Document, references: Sequence[Dict[str, Any]]) -> Optional[Dict[int, List[int]]]:
    """``number -> reference positions`` read from the printed list, or None when positions have to do.

    The list the checker holds can be shorter than the printed one (duplicates
    are merged, an entry may not have been read), which shifts every later
    position. Matching titles against the numbered entries avoids linking a
    citation to the wrong work.
    """
    if not document.entries or not references:
        return None
    entries = [(number, fold(text).replace(' ', '')) for number, text in document.entries]
    mapping: Dict[int, List[int]] = {}
    matched = 0
    for position, reference in enumerate(references):
        title = fold(cited_fields(reference).get('title')).replace(' ', '')
        if len(title) < 12:
            continue
        numbers = [number for number, text in entries if title in text]
        for number in numbers:
            mapping.setdefault(number, []).append(position)
        matched += bool(numbers)
    if matched < 0.6 * len(references):
        own = {position: _n._ref_index(reference, position + 1) for position, reference in enumerate(references)}
        agrees = all(own[position] == number for number, positions in mapping.items() for position in positions)
        if agrees and (len(entries) == len(references) or matched >= 3 or len(entries) < 0.5 * len(references)):
            return None
        # The printed list is another length or in another order: only entries that were recognised are linked.
        return mapping
    # A reference without a usable title keeps its place between its neighbours.
    placed = {position for positions in mapping.values() for position in positions}
    for position in range(len(references)):
        if position in placed:
            continue
        left = next((number for number, values in mapping.items() if position - 1 in values), 0 if position == 0 else None)
        right = next((number for number, values in mapping.items() if position + 1 in values),
                     len(entries) + 1 if position == len(references) - 1 else None)
        if left is not None and right is not None and right - left == 2:
            mapping.setdefault(left + 1, []).append(position)
    return mapping


# ---------------------------------------------------------------------------
# Style
# ---------------------------------------------------------------------------

def _detector_view(text: str) -> str:
    """The text in forms the detector knows, for counting only.

    It does not see a superscript printed after the full stop, or a
    parenthesis holding several author-year citations. A name and year right
    before a number, "Roe et al. (2020) [4]", is one numeric citation.
    """
    text = _NAMED_NUMBER.sub(lambda m: m.group('number'), text)
    text = _AFTER_STOP.sub(lambda m: m.group(2) + m.group(1), text)

    def split(match: 're.Match[str]') -> str:
        parts = [_PART.match(_LEAD_IN.sub('', part.strip())) for part in match.group(1).split(';')]
        parts = [part for part in parts if part and fold(part.group('first')) not in _NOT_NAMES]
        if not parts:
            return match.group(0)
        return ' '.join('(%s, %s)' % (fold(part.group('first')).split()[-1].capitalize(), part.group('years')[:4]) for part in parts)

    return _PARENTHESIS.sub(split, text)


def detect_style(document: Document, references: Sequence[Dict[str, Any]]) -> Tuple[Optional[str], float, Optional[str], int]:
    """``(style, confidence, abstain reason, citations counted)``."""
    text = document.text
    if document.kind == 'latex' and _LATEX_KEYS.search(text):
        return 'latex-key', 1.0, None, len(_LATEX_KEYS.findall(text))
    highest = max([_n._ref_index(ref, i + 1) for i, ref in enumerate(references)] + [n for n, _ in document.entries] + [0])
    style, confidence, counts = _n._detect_scheme(_detector_view(text), len(references), highest)
    total = max(counts.get(name, 0) for name in ('bracket', 'superscript', 'paren', 'author-year', 'alpha-key'))
    if style == 'mixed':
        return None, confidence, 'mixed', total
    if style is None:
        return None, confidence, 'no_citations' if total == 0 else 'too_few', total
    if counts.get(style, 0) < _n._MIN_NUMERIC_MARKERS:
        return None, confidence, 'too_few', total
    return style, confidence, None, total


# ---------------------------------------------------------------------------
# Numeric styles
# ---------------------------------------------------------------------------

def _numeric_matches(text: str, style: str) -> List['re.Match[str]']:
    pattern = {'bracket': _n._BRACKET_PAT, 'paren': _n._PAREN_PAT, 'superscript': _SUPER}[style]
    kept = []
    for match in pattern.finditer(text):
        left = text[max(0, match.start() - 40):match.start()]
        inner = match.group(0).translate(_n._SUPERSCRIPT_MAP)
        if re.search(r'(?<![\d.])0(?![\d.])', inner):
            continue                                  # [0, 1] is an interval
        if style == 'superscript':
            if _n._superscript_is_exponent(text, match.start()):
                continue
            word = re.search(r'([^\W\d_]+)$', left)
            if word and word.group(1).lower() in _UNITS:
                continue
            numbers = re.findall(r'\d+', inner)
            if any(len(number) > 3 for number in numbers) or (len(numbers) == 1 and int(numbers[0]) > 200):
                continue
        else:
            if _CROSSREF.search(left):
                continue
            if _INTERVAL.search(left) and len(re.findall(r'\d+', inner)) == 2:
                continue
        if style == 'paren':
            before = left.rstrip()
            if not before or before[-1] in '.!?:;' or left.endswith('\n'):
                continue                              # "(1) We propose ... (2) We show ..."
            if not re.search(r'[A-Za-z]{2,}[)\]"\u201d,%]*$', before):
                continue                              # an equation number or a statistic
        if style == 'bracket' and (not left.strip() or left.endswith('\n')) and not re.match(r'\s+[a-z]', text[match.end():match.end() + 3]):
            continue                                  # "[1] First item" at the start of a paragraph
        kept.append(match)
    return kept


def _numeric_mentions(document: Document, references: Sequence[Dict[str, Any]], style: str
                      ) -> Tuple[List[Mention], str]:
    text = document.text
    printed = printed_numbers(document, references)
    if printed is not None:
        numbers, source = printed, 'printed'
    else:
        numbers, source = {}, 'position'
        for position, reference in enumerate(references):
            numbers.setdefault(_n._ref_index(reference, position + 1), []).append(position)

    def add(mention: Mention, values: Sequence[int]) -> None:
        for value in values:
            targets = numbers.get(value, [])
            if len(targets) == 1:
                if targets[0] not in mention.refs:
                    mention.refs.append(targets[0])
            else:
                mention.unresolved.append({'token': str(value), 'reason': 'ambiguous' if targets else 'no_entry'})

    mentions: List[Mention] = []
    previous: Optional['re.Match[str]'] = None
    previous_inner = ''
    for match in _numeric_matches(text, style):
        inner = match.group(0).translate(_n._SUPERSCRIPT_MAP).replace('\u207b', '-').replace('\u00b7', ',').strip('[]() \t')
        inner = re.sub(r'\s*([,;\u2010-\u2015\u2212-])\s*', r'\1', inner)
        values, beyond, errors = _n._expand_marker(inner, 999)
        between = text[previous.end():match.start()] if previous else None
        bridged = _n._span_bridged_range(text, previous, match, previous_inner, inner) if style != 'superscript' else None
        joined = previous is not None and mentions and (bridged or re.fullmatch(r'\s*[,;]?\s*', between or 'x'))
        if joined:
            mention = mentions[-1]
            mention.end = match.end()
            mention.marker = text[mention.start:mention.end]
        else:
            mention = Mention(match.start(), match.end(), match.group(0), style)
            mentions.append(mention)
        if bridged:
            low, high = bridged
            if low < high and high - low <= _n._MAX_RANGE_SPAN:
                add(mention, range(low + 1, high))
            elif low > high:
                mention.unresolved.append({'token': mention.marker, 'reason': 'bad_range'})
        add(mention, values)
        for value in beyond:
            mention.unresolved.append({'token': str(value), 'reason': 'no_entry'})
        for _reason, low, high in errors:
            mention.unresolved.append({'token': f'{low}-{high}', 'reason': 'bad_range'})
        previous, previous_inner = match, inner
    return mentions, source


# ---------------------------------------------------------------------------
# Author-year, alphabetic and LaTeX keys
# ---------------------------------------------------------------------------

class _AuthorYear:
    def __init__(self, references: Sequence[Dict[str, Any]]):
        self._rows = [(position, _surnames(ref), *_year(ref), _authors_complete(ref)) for position, ref in enumerate(references)]

    def knows(self, name: str) -> bool:
        last = _last_name(name)
        return any(row[1] and row[1][0] == last for row in self._rows)

    def resolve(self, first: str, others: Sequence[str], et_al: bool, year: str, suffix: str) -> Tuple[Optional[int], str]:
        last = _last_name(first)
        rows = [row for row in self._rows if row[1] and row[1][0] == last and row[2] == year]
        if not rows:
            return None, 'no_entry'
        if others:
            second = _last_name(others[0])
            exact = [row for row in rows if len(row[1]) > 1 and row[1][1] == second]
            if not exact:
                # A second author that no entry has is a different work.
                rows = [row for row in rows if len(row[1]) < 2 and not row[4]]
                if not rows:
                    return None, 'no_entry'
            else:
                rows = exact
        elif et_al:
            # "Roe et al." is not the paper Roe wrote alone.
            rows = [row for row in rows if len(row[1]) > 1 or not row[4]]
        if suffix:
            # "2020b" is not the entry "2020a".
            rows = [row for row in rows if row[3] == suffix] or [row for row in rows if not row[3]]
        if not rows:
            return None, 'no_entry'
        if len(rows) > 1:
            several = [row for row in rows if (len(row[1]) > 2 if et_al else len(row[1]) == 1 + len(others))]
            rows = several or rows
        # "2020" with only "2020a" in the list: there is a 2020b that was not read.
        if len(rows) == 1 and (suffix or not rows[0][3]):
            return rows[0][0], ''
        return None, 'ambiguous'


def _expand_years(text: str) -> List[Tuple[str, str]]:
    """``2020a,b, 2021`` -> ``[('2020','a'), ('2020','b'), ('2021','')]``."""
    out: List[Tuple[str, str]] = []
    for token in re.split(r'\s*(?:,|and|&)\s*', text):
        match = re.fullmatch(r'(\d{4})([a-z]?)', token)
        if match:
            out.append((match.group(1), match.group(2)))
        elif out and re.fullmatch(r'[a-z]', token):
            out.append((out[-1][0], token))
    return out


def _other_names(rest: str) -> List[str]:
    return [name.strip() for name in re.split(r'\s*,\s*|\s+(?:and|&|und|et|y)\s+|^\s*(?:and|&|und|et|y)\s+', rest or '')
            if name.strip() and name.strip() not in ('and', '&')]


def _author_year_mentions(document: Document, references: Sequence[Dict[str, Any]]) -> List[Mention]:
    text = document.text
    index = _AuthorYear(references)
    mentions: List[Mention] = []

    def add(mention: Mention, first: str, others: Sequence[str], et_al: bool, years: str) -> None:
        for year, suffix in _expand_years(years):
            position, problem = index.resolve(first, others, et_al, year, suffix)
            if position is None:
                token = first + (' et al.' if et_al else '') + f' {year}{suffix}'
                mention.unresolved.append({'token': token, 'reason': problem})
            elif position not in mention.refs:
                mention.refs.append(position)

    for match in _PARENTHESIS.finditer(text):
        if not re.search(r'(?:1[89]|20)\d{2}', match.group(1)):
            continue
        mention = Mention(match.start(), match.end(), match.group(0), 'author-year')
        for part in match.group(1).split(';'):
            found = _PART.match(_LEAD_IN.sub('', part.strip()))
            if not found:
                continue
            first = found.group('first')
            if fold(first) in _NOT_NAMES and not index.knows(first):
                continue
            add(mention, first, _other_names(found.group('rest')), bool(found.group('etal')), found.group('years'))
        if mention.refs or mention.unresolved:
            mentions.append(mention)
    taken = [(mention.start, mention.end) for mention in mentions]      # in text order, apart from each other
    pointer = 0
    for match in _NARRATIVE.finditer(text):
        first = match.group('first')
        while pointer < len(taken) and taken[pointer][1] <= match.start():
            pointer += 1
        if pointer < len(taken) and taken[pointer][0] < match.end():
            continue
        if fold(first) in _NOT_NAMES or (not index.knows(first) and not match.group('etal') and not match.group('other')):
            continue
        mention = Mention(match.start(), match.end(), match.group(0), 'author-year')
        add(mention, first, [match.group('other')] if match.group('other') else [], bool(match.group('etal')), match.group('years'))
        if mention.refs or mention.unresolved:
            mentions.append(mention)
    return sorted(mentions, key=lambda mention: mention.start)


def _alpha_style_key(reference: Dict[str, Any]) -> Optional[Tuple[str, str]]:
    """The key BibTeX's ``alpha`` style prints for a reference."""
    label = str(cited_fields(reference).get('bibitem_label') or '')
    match = _n._ALPHAKEY_ONE.fullmatch(label.strip('[] '))
    if match:
        return (match.group(1) + match.group(2)).lower(), match.group(3) + match.group(4)
    names, (year, suffix) = _surnames(reference), _year(reference)
    if not names or not year:
        return None
    if len(names) == 1:
        stem = names[0][:3]
    elif len(names) <= 4:
        stem = ''.join(name[0] for name in names)
    else:
        stem = ''.join(name[0] for name in names[:3]) + '+'
    return stem, year[2:] + suffix


def _alpha_mentions(document: Document, references: Sequence[Dict[str, Any]]) -> List[Mention]:
    positions = {position: position + 1 for position in range(len(references))}
    loose, _ = _n._build_alpha_key_map([cited_fields(ref) for ref in references], positions)
    keys = [_alpha_style_key(ref) for ref in references]
    suffixes = [key[1][2:] if key else _year(ref)[1] for key, ref in zip(keys, references)]
    mentions = []
    for match in _n._ALPHAKEY_PAT.finditer(document.text):
        mention = Mention(match.start(), match.end(), match.group(0), 'alpha-key')
        for token in _n._ALPHAKEY_ONE.finditer(match.group(0)):
            stem, year, suffix = (token.group(1) + token.group(2)).lower(), token.group(3), token.group(4)
            found = [i for i, key in enumerate(keys) if key and key[0] == stem and key[1] == year + suffix]
            if not found:
                found = [i for i, key in enumerate(keys) if key and key[0] == stem and key[1][:2] == year]
            if not found:
                found = sorted(loose.get(_n._norm_alpha_key(token.group(1), year), ()))
            if suffix:
                found = [i for i in found if suffixes[i] in ('', suffix)]
            if len(found) == 1 and (suffix or not suffixes[found[0]]):
                if found[0] not in mention.refs:
                    mention.refs.append(found[0])
            else:
                mention.unresolved.append({'token': token.group(0), 'reason': 'ambiguous' if found else 'no_entry'})
        if mention.refs or mention.unresolved:
            mentions.append(mention)
    return mentions


def _latex_mentions(document: Document, references: Sequence[Dict[str, Any]]) -> List[Mention]:
    by_key: Dict[str, List[int]] = {}
    for position, reference in enumerate(references):
        fields = cited_fields(reference)
        for name in ('bibtex_key', 'bibitem_key'):
            if fields.get(name):
                by_key.setdefault(str(fields[name]).strip(), []).append(position)
    mentions = []
    for match in _LATEX_KEYS.finditer(document.text):
        mention = Mention(match.start(), match.end(), match.group(0), 'latex-key')
        for key in re.findall(r'@([^;\]]+)', match.group(0)):
            found = by_key.get(key.strip(), [])
            if len(found) == 1:
                if found[0] not in mention.refs:
                    mention.refs.append(found[0])
            else:
                mention.unresolved.append({'token': key.strip(), 'reason': 'ambiguous' if found else 'no_entry'})
        mentions.append(mention)
    return mentions


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def find_mentions(document: Document, references: Sequence[Dict[str, Any]]) -> CitationScan:
    """Every in-text citation with the references it points to, or an abstention."""
    if not document.text.strip():
        return CitationScan(None, 0.0, True, 'no_text')
    if not references:
        return CitationScan(None, 0.0, True, 'no_references')
    style, confidence, reason, _total = detect_style(document, references)
    if style is None:
        return CitationScan(None, round(confidence, 3), True, reason)
    source = None
    if style in ('bracket', 'paren', 'superscript'):
        mentions, source = _numeric_mentions(document, references, style)
        if style == 'superscript':
            # Raised numbers beside the authors' names are affiliations.
            mentions = [mention for mention in mentions if mention.start >= document.body_start]
    elif style == 'author-year':
        mentions = _author_year_mentions(document, references)
    elif style == 'alpha-key':
        mentions = _alpha_mentions(document, references)
    else:
        mentions = _latex_mentions(document, references)
    if not mentions:
        return CitationScan(style, round(confidence, 3), True, 'no_citations', numbering=source)
    linked = sum(len(mention.refs) for mention in mentions)
    loose = sum(len(mention.unresolved) for mention in mentions)
    if not linked or loose > 2 * linked:
        return CitationScan(style, round(confidence, 3), True, 'list_mismatch', numbering=source)
    return CitationScan(style, round(confidence, 3), False, None, mentions, source)
