"""Read a printed number from the text around it.

Everything here works on folded text (see :mod:`textmatch`). A form that can
be read in two ways is refused, not guessed.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import List

from refchecker.curation.textmatch import SUPERSCRIPTS

_SUP_DIGITS = str.maketrans('⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻', '0123456789+-')
_LESS = r'(?:less|fewer|lower|smaller|younger|shorter|earlier)'
_MORE = r'(?:more|greater|higher|larger|older|longer|later)'
_NOT = r"(?:\bnot|\bno|\bnever|\bcannot|n't)"
#: Words printed before a number, longest and negated forms first: "not more
#: than" must never be read as "more than".
_QUALIFIER_WORDS = tuple((re.compile(rf'(?:^|[\s(])(?:{words})\s+$', re.IGNORECASE), sign) for words, sign in (
    (rf'(?:not?|never|cannot be|n.t be)\s+(?:be\s+)?(?:any\s+)?{_MORE} than', '≤'),
    (rf'(?:not?|never|cannot be|n.t be)\s+(?:be\s+)?(?:any\s+)?{_LESS} than', '≥'),
    (r'(?:(?:did|do|does|was|were|is|are|must|should|may|will|could|can) ?(?:not|n.t)|cannot|not|never|without) '
     r'(?:to )?(?:exceed(?:ing|ed)?|surpass(?:ing|ed)?|go(?:ing)? (?:above|over)|(?:be )?(?:above|over))', '≤'),
    (r'(?:not|never) (?:fall(?:ing)? |go(?:ing)? |be )?(?:below|under)', '≥'),
    (rf'(?:{_LESS} than|below|under) or equal to|equal to or (?:{_LESS} than|below)|up to and including', '≤'),
    (rf'(?:{_MORE} than|above) or equal to|equal to or (?:{_MORE} than|above)', '≥'),
    (r'at (?:the )?(?:very )?least|(?:a )?minimum of', '≥'),
    (r'at (?:the )?(?:very )?most|up to|(?:a )?maximum of', '≤'),
    (rf'{_LESS} than|below|under', '<'),
    (rf'{_MORE} than|above|over|(?:exceed|surpass)(?:s|ed|ing)?|in excess of', '>'),
    (r'approximately|approx\.?|about|around|roughly|nearly|almost|circa|ca\.?|some', '~'),
))
#: Any of these close before a number, and not read by a rule above, makes the bound unclear.
_COMPARISON = re.compile(rf'\b(?:{_LESS}|{_MORE}) than\b|\b(?:exceed|surpass)\w*|\bat (?:the )?(?:least|most)\b|\bup to\b|'
                         r'\b(?:minimum|maximum) of\b|\bas (?:much|many|high|large|little|few|low|small) as\b|\bupwards? of\b|'
                         r'\b(?:limited|restricted) to\b|\bcapped at\b|\ba (?:minimum|maximum)$', re.IGNORECASE)
#: "greater than, or equal to, 5" and "5-fold higher than 3" hold a comparison the rules above would misread.
_HALF_BOUND = re.compile(rf'\b(?:or equal to|(?:or|and) including),?\s*$|(?:{_NOT}|\bno longer)\s*$', re.IGNORECASE)
_TIMES_MORE = re.compile(rf'(?:-?fold|\btimes|\btwice|\bhalf|%)\s+{_MORE} than\s+$|'
                         rf'(?:-?fold|\btimes|%)\s+{_LESS} than\s+$', re.IGNORECASE)
_TIME_AFTER = re.compile(r'^\s*-?\s*(?:s|sec|min|h|hr|d|wk|mo|y|yr|seconds?|minutes?|hours?|days?|weeks?|months?|years?)\b', re.IGNORECASE)
_NUMBER_WORD = (r'(?:one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|fifteen|twenty|thirty|forty|fifty|hundred)')
_UNIT_WORDS = r'(?:\s*-?\s*(?:%|[^\s\d.,;:()]+))?(?:\s(?:of age|old))?'
_CLAUSE_END = r'(?=\s*(?:[.,;:)\]]|$))'
_TRAILING_BOUNDS = (
    (re.compile(rf'^{_UNIT_WORDS},? or {_MORE}\b(?! than)|^{_UNIT_WORDS},? (?:or|and) (?:above|over|older|up|upwards?|beyond)\b(?!\s*[\d<>])|'
                rf'^{_UNIT_WORDS} at (?:the )?least{_CLAUSE_END}|^{_UNIT_WORDS} minimum{_CLAUSE_END}|^\+(?!\s*[\d/])', re.I), '≥'),
    (re.compile(rf'^{_UNIT_WORDS},? or {_LESS}\b(?! than)|^{_UNIT_WORDS},? (?:or|and) (?:below|under|younger)\b(?!\s*[\d<>])|'
                rf'^{_UNIT_WORDS} at (?:the )?most{_CLAUSE_END}|^{_UNIT_WORDS} maximum{_CLAUSE_END}', re.I), '≤'),
)
_LOOSE_TRAILING = re.compile(rf'^[^.;:,()\d]{{0,60}}\b(?:or (?:{_MORE}|{_LESS}|above|below|over|under)\b(?! than)(?!\s*[\d<>])|at (?:the )?(?:most|least)\b)', re.I)
_CHANGE = re.compile(r'\b(?:increas|decreas|rose|rise|rising|fell|fall|drop|declin|reduc|improv|grew|grow|chang|went|escalat|titrat|'
                     r'shift|moved|climb|lowered|rais|worsen|dropp|progress)\w*', re.I)
#: Words and marks that multiply a number: 1.5 million, 12k, 5 dozen.
_SCALE_AFTER = re.compile(
    r'^[⁰¹²³⁴⁵⁶⁷⁸⁹]*(?:\s*(?:,|and|or|to|-)\s*[\d.,]*\d)*(?:\s*-?\s*(?:hundreds?|thousands?|millions?|billions?|trillions?|'
    r'dozens?|lakhs?|crores?|mio|bn|mn)\b|(?-i:k)(?![\w/]))', re.I)
_SCALE_WORDS = r'(?:hundreds|thousands?|millions?|billions?|trillions?|lakhs?|crores?)'
_SCALE_IN_LABEL = re.compile(
    r'(?<![\d.])(?<!\d )(?:×|(?<!\w)[x*])\s*(?:10(?:\^?[+-]?\d+|[⁺⁻]?[⁰¹²³⁴⁵⁶⁷⁸⁹]+)|1(?:,?000)+\b)|'
    r"(?<!per )(?<![\d.] )\b" + _SCALE_WORDS + r"\b|(?<![\d,.])'?0{3}s?\b|\b1,?000s\b", re.I)
#: A bare power of ten counts in a column or row label; in a caption it is usually a P value.
_POWER_IN_LABEL = re.compile(r'(?<![<>≤≥=\d.×xX*])(?<![<>≤≥=×xX*\d]\s)\b10(?:\^[+-]?\d+|[⁺⁻]?[⁰¹²³⁴⁵⁶⁷⁸⁹]+)')
_LOG = re.compile(r'(?<![^\W\d_])(?:log(?:arithm(?:ic)?)?|(?-i:ln))(?:\s?(?:10|2|e)|[₀-₉]+)?(?![^\W\d_])(?!-?\s?(?:rank|likelihood|odds|normal|book))', re.I)
_SYMBOLS = {'<': '<', '>': '>', '≤': '≤', '≥': '≥', '<=': '≤', '=<': '≤', '>=': '≥', '⩽': '≤', '⩾': '≥',
            '~': '~', '≈': '~', '∼': '~'}
_MANTISSA = r'(?:\d+(?:[.,\u00b7]\d+)*|[.\u00b7]\d+)'
_NUMBER = re.compile(
    rf'^(?P<sign>[+-]?)\s*(?:(?P<mantissa>{_MANTISSA})'
    rf'(?:\s*[×xX*\u00b7]\s*10(?:\^(?P<caret>[+-]?\d+)|(?P<sup>[⁺⁻]?[⁰¹²³⁴⁵⁶⁷⁸⁹]+))|[eE](?P<e>[+-]?\d+))?)(?P<note>[{SUPERSCRIPTS}]*)$')
_POWER = re.compile(r'^(?P<sign>[+-]?)10(?:\^(?P<caret>[+-]?\d+)|(?P<sup>[⁺⁻]?[⁰¹²³⁴⁵⁶⁷⁸⁹]+))$')
_FLAT_POWER = re.compile(r'(?:^|[×xX*\u00b7]\s*)10\s?-\s?\d|[×xX*\u00b7]\s*10\d')

#: Printed in place of a number. Kept as printed, never turned into 0 or blank.
MISSING_MARKER = re.compile(
    r'^(?:NR|ND|N\.?D\.?|NA|N/A|n/a|n\.?d\.?|n\.?r\.?|NS|BLQ|BLOQ|BQL|LOD|<\s*LOD|<\s*LOQ|below (?:the )?(?:LOD|LOQ|'
    r'limit of (?:detection|quantification)|detection limit)|not (?:reported|detected|determined|available|applicable|'
    r'measured|tested)|-{1,3}|\.\.\.|…)$', re.IGNORECASE)


#: Characters looked at on each side of a number.
WINDOW = 300
_SHORT_UNIT = r'(?:%|°\s?[CF]|(?:years|weeks|months|minutes|seconds)\b|[^\W\d_]{1,5}(?:\s?/\s?[^\W\d_]{1,4})?)'


class NumberProblem(ValueError):
    """The printed text does not give one unambiguous number. ``code`` is a verifier reason."""

    def __init__(self, code: str, message: str = '') -> None:
        super().__init__(message or code)
        self.code = code


@dataclass
class Printed:
    value: Decimal
    qualifier: str = ''
    percent: bool = False
    notes: List[str] = field(default_factory=list)
    spread: str = ''


def scale_in_label(text: str, *, caption: bool = False) -> str:
    """The multiplier a label prints for its numbers (``×10³``, ``thousands``), or ''."""
    found = _SCALE_IN_LABEL.search(text) or (None if caption else _POWER_IN_LABEL.search(text))
    return found.group(0).strip() if found else ''


def log_in(text: str) -> str:
    """The logarithm a label or a phrase names, or ''. Test names such as log-rank do not count."""
    found = _LOG.search(text)
    return found.group(0) if found else ''


def uses_decimal_comma(text: str) -> bool:
    """True when the text writes decimals with a comma (``0,25``)."""
    return bool(re.search(r'(?<![\d.,])0,\d', text))


def _mantissa(text: str, decimal_comma: bool, thin_groups: bool) -> Decimal:
    if '\u00b7' in text:
        if text.count('\u00b7') > 1 or ',' in text or '.' in text:
            raise NumberProblem('ambiguous_number')
        text = text.replace('\u00b7', '.')
    if thin_groups:
        return Decimal(text)
    if re.fullmatch(r'\d+', text):
        return Decimal(text)
    if re.fullmatch(r'\d*\.\d+', text):
        if decimal_comma and re.fullmatch(r'[1-9]\d{0,2}\.\d{3}', text):
            raise NumberProblem('ambiguous_number')
        return Decimal(text)
    if re.fullmatch(r'\d{1,3}(?:,\d{3})+\.\d+|\d{1,3}(?:,\d{3}){2,}', text):
        return Decimal(text.replace(',', ''))
    if re.fullmatch(r'\d{1,3}(?:\.\d{3})+,\d+|\d{1,3}(?:\.\d{3}){2,}', text):
        return Decimal(text.replace('.', '').replace(',', '.'))
    if re.fullmatch(r'[1-9]\d{0,2},\d{3}', text):
        raise NumberProblem('ambiguous_number', 'a comma before three digits can be a decimal or a thousands mark')
    if re.fullmatch(r'\d+,\d+', text):
        return Decimal(text.replace(',', '.'))
    raise NumberProblem('ambiguous_number')


def parse_number(printed: str, *, decimal_comma: bool = False, original: str = '') -> Printed:
    """The number in *printed* (folded). *original* is the same text before folding."""
    text = printed.strip()
    result = Printed(Decimal(0))
    match = re.match(r'^(<=|>=|=<|[<>≤≥⩽⩾~≈∼])\s*', text)
    if match:
        result.qualifier = _SYMBOLS[match.group(1)]
        text = text[match.end():]
    if text.endswith('%'):
        result.percent = True
        text = text[:-1].rstrip()
    thin = False
    if re.fullmatch(r'[+-]?\d{1,3}(?: \d{3})+(?:\.\d+)?', text):
        gaps = [char for char in original.strip() if char.isspace()]
        if gaps and all(char in '\u2009\u202f\u00a0' for char in gaps):
            text, thin = text.replace(' ', ''), True
        else:
            raise NumberProblem('ambiguous_number', 'digits separated by an ordinary space')
    if _FLAT_POWER.search(text):
        raise NumberProblem('ambiguous_exponent')
    power = _POWER.match(text)
    if power:
        exponent = int(power.group('caret') or power.group('sup').translate(_SUP_DIGITS))
        result.value = Decimal(1).scaleb(exponent)
        if power.group('sign') == '-':
            result.value = -result.value
        return result
    match = _NUMBER.match(text)
    if not match:
        raise NumberProblem('not_a_number')
    try:
        value = _mantissa(match.group('mantissa'), decimal_comma, thin)
        exponent = match.group('caret') or match.group('e') or (match.group('sup') or '').translate(_SUP_DIGITS)
        if exponent:
            if abs(int(exponent)) > 400:
                raise NumberProblem('not_a_number')
            value = value.scaleb(int(exponent))
    except InvalidOperation as exc:
        raise NumberProblem('not_a_number') from exc
    if match.group('note'):
        result.notes.append(f"superscript {match.group('note')} read as a footnote mark")
    result.value = -value if match.group('sign') == '-' else value
    return result


def check_surroundings(text: str, start: int, end: int, result: Printed) -> None:
    """Make sure *text[start:end]* is a whole number and note what stands next to it.

    Raises :class:`NumberProblem` when it is part of a longer number, a range
    or a name, or when its sign or exponent was left out.
    """
    before, after = text[max(0, start - WINDOW):start], text[end:end + WINDOW]
    first = text[start]
    signed = first in '+-'
    if before:
        previous = before[-1]
        if previous.isdigit() and previous not in SUPERSCRIPTS:
            raise NumberProblem('range_not_single_value' if signed else 'part_of_number')
        if first.isdigit() and previous in '.,\u00b7' and re.search(r'\d[.,\u00b7]$', before):
            raise NumberProblem('part_of_number')
        if first.isdigit() and (previous.isalpha() or previous == '_'):
            raise NumberProblem('part_of_word')
        if not signed and previous == '-':
            if re.search(r'[\d%]\s?-$', before):
                raise NumberProblem('range_not_single_value')
            if re.search(r'[^\W\d_]-$', before):
                raise NumberProblem('part_of_word')
            raise NumberProblem('sign_mismatch')
        if re.search(r'\b(?:minus|negative)\s+$', before, re.I) and not signed:
            raise NumberProblem('sign_mismatch', 'the sign is printed as a word')
        if re.search(rf'\d\s*{_SHORT_UNIT}?\s-\s$', before):
            raise NumberProblem('range_not_single_value')
        if re.search(r'10\^$', before):
            raise NumberProblem('part_of_number')
        joined = re.search(rf'(?P<from>\bfrom\s+)?[-+]?[\d.]+\s*{_SHORT_UNIT}?\s+(?:to|through)\s+$', before)
        if joined:
            _change_or_range(before[:joined.start()], bool(joined.group('from')), result)
        if re.search(rf'\b{_NUMBER_WORD}\s+(?:to|through)\s+$', before, re.I):
            raise NumberProblem('range_not_single_value')
        if re.search(rf'\bbetween\s+[-+<>≤≥~]?\s*[\d.,]*\d\s*{_SHORT_UNIT}?\s+and\s+$', before, re.I):
            raise NumberProblem('range_not_single_value')
        if re.search(r'\d\s*(?:' + _SHORT_UNIT + r')?\s*[(\[]\s*$', before):
            result.notes.append('printed in brackets after another number')
        if re.search(r'(?:±|\+/-|\bplus or minus|\bplus/minus)\s*$', before):
            result.notes.append('printed after ±')
    if re.match(r'\s?-\s?[\d.]', after) or re.match(r'\s-\s', after) and re.match(r'\s-\s\d', after):
        raise NumberProblem('range_not_single_value')
    if re.match(r'[.,\u00b7]\d', after):
        raise NumberProblem('part_of_number')
    if re.match(r'\s*[×xX*]\s*10', after) or re.match(r'\^|[eE][+-]?\d', after):
        raise NumberProblem('exponent_omitted')
    if after[:1] in tuple('½¼¾⅓⅔⅛'):
        raise NumberProblem('not_a_number', 'a fraction follows the number')
    if re.match(r'(?:st|nd|rd|th|D)\b', after) and text[end - 1].isdigit():
        raise NumberProblem('part_of_word')
    joined = re.match(rf'\s*{_SHORT_UNIT}?\s+(?:to|through)\s+[-+]?[\d.]', after)
    if joined:
        origin = re.search(r'\bfrom\s+$', before)
        _change_or_range(before[:origin.start()] if origin else before, bool(origin), result)
    if re.search(r'\bbetween\s+$', before, re.I) and re.match(rf'\s*{_SHORT_UNIT}?\s+and\s+[-+<>≤≥~]?\s*[\d.]', after):
        raise NumberProblem('range_not_single_value')
    scale = _SCALE_AFTER.match(after)
    if scale:
        raise NumberProblem('scale_not_applied', f'The source prints "{text[start:end]}{scale.group(0)}".')
    mark = re.match(f'[{SUPERSCRIPTS}]+', after)
    if mark:
        if re.search(r'(?:^|\D)10$', text[start:end]):
            raise NumberProblem('exponent_omitted')
        result.notes.append(f'superscript {mark.group(0)} read as a footnote mark')
        after = after[mark.end():]
    fraction = re.match(r'\s?/\s?\d+', after)
    if fraction:
        result.notes.append(f'printed as {text[start:end]}{fraction.group(0)}')
    if after.startswith(('%', ' %')):
        result.percent = True
    _read_bound(before, after, result)
    if re.match(r'\s?-\s?fold\b', after, re.I):
        result.notes.append(f'printed as {text[start:end]}-fold')
    spread = re.match(rf'\s*(?:%|[^\W\d_]{{1,6}}(?:/[^\W\d_]{{1,4}})?)?\s*(±\s*{_MANTISSA})', after)
    if spread:
        result.spread = spread.group(1)
    else:
        bracket = re.match(r'\s*(?:%|[^\W\d_]{1,6}(?:/[^\W\d_]{1,4})?)?\s*([(\[][^)\]]{0,60}\d[^)\]]{0,60}[)\]])', after)
        if bracket:
            result.notes.append(f'followed by {bracket.group(1)}')


def _change_or_range(earlier: str, starts_with_from: bool, result: Printed) -> None:
    """``from 3 to 5`` is two values after a verb of change, and a range otherwise."""
    clause = re.split(r'[.;:]\s', earlier)[-1]
    if not starts_with_from or re.search(r'\brang', clause) or not _CHANGE.search(clause):
        raise NumberProblem('range_not_single_value')
    result.notes.append('one end of a change printed as "from ... to ..."')


def _read_bound(before: str, after: str, result: Printed) -> None:
    """Set the sign of a bound printed in symbols or words. A bound no rule reads is refused."""
    symbol = re.search(r'(<=|>=|=<|[<>≤≥⩽⩾~≈∼])\s*$', before)
    lead = before[:symbol.start()] if symbol else before
    signs = [result.qualifier] if result.qualifier else [_SYMBOLS[symbol.group(1)]] if symbol else []
    # Commas, brackets and full stops end the phrase that can hold a bound.
    phrase = re.split(r'[.;:,()\[\]]\s*(?=\S)', lead)[-1]
    rest = phrase
    for pattern, sign in _QUALIFIER_WORDS:
        found = pattern.search(phrase)
        if found:
            signs.append(sign)
            rest = phrase[:found.start()]
            break
    # "over 3 days" is a duration in one paper and a bound in the next.
    if re.search(r'\b(?:over|under)\s+$', phrase, re.I) and _TIME_AFTER.match(after):
        raise NumberProblem('bound_not_clear')
    if _TIMES_MORE.search(lead) or not signs and _HALF_BOUND.search(lead):
        raise NumberProblem('bound_not_clear')
    near = ' '.join(rest.split()[-6:])
    if _COMPARISON.search(near) or signs and re.search(rf'{_NOT}(?:\s+\w+)?\s*$', near, re.I):
        raise NumberProblem('bound_not_clear')
    trailing = next((sign for pattern, sign in _TRAILING_BOUNDS if pattern.search(after)), '')
    if trailing:
        signs.append(trailing)
    elif _LOOSE_TRAILING.search(after):
        raise NumberProblem('bound_not_clear')
    if re.match(rf'\s*{_SHORT_UNIT}?\s*(?:<=|>=|=<|[<>≤≥⩽⩾])', after):
        raise NumberProblem('bound_not_clear')
    if len(set(signs)) > 1:
        raise NumberProblem('bound_not_clear')
    result.qualifier = signs[0] if signs else ''


def spread_kind(context: str) -> str:
    """What ± stands for, only when the text says so."""
    kinds = []
    if re.search(r'\bS\.?D\.?s?\b|standard deviation', context):
        kinds.append('SD')
    if re.search(r'\bS\.?E\.?M?\.?s?\b|standard error', context):
        kinds.append('SEM' if re.search(r'\bS\.?E\.?M\b|standard error of the mean', context) else 'SE')
    if re.search(r'\bCIs?\b|confidence interval', context):
        kinds.append('CI')
    return kinds[0] if len(kinds) == 1 else 'kind not stated'


