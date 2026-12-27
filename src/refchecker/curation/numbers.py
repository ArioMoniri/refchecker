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
_QUALIFIER_WORDS = (
    (r'(?:less|fewer|lower) than|below|under', '<'),
    (r'(?:more|greater|higher) than|above|over', '>'),
    (r'at least|no (?:less|fewer) than|minimum of', '≥'),
    (r'at most|up to|no more than|maximum of', '≤'),
    (r'approximately|approx\.?|about|around|roughly|nearly|almost|circa|ca\.?', '~'),
)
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
    before, after = text[:start], text[end:]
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
        if re.search(r'\d\s*(?:%|[^\W\d_]{1,5})?\s-\s$', before):
            raise NumberProblem('range_not_single_value')
        if re.search(r'10\^$', before):
            raise NumberProblem('part_of_number')
        joined = re.search(r'(?P<from>\bfrom\s+)?[\d.]+\s*(?:%|[^\W\d_]{1,5})?\s+to\s+$', before)
        if joined and (not joined.group('from') or re.search(r'\brang', before[-80:])):
            raise NumberProblem('range_not_single_value')
        if re.search(r'±\s*$', before):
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
    joined = re.match(r'\s*(?:%|[^\W\d_]{1,5})?\s+to\s+[\d.]', after)
    if joined and (not re.search(r'\bfrom\s+$', before) or re.search(r'\brang\w*\s+from\s+$', before)):
        raise NumberProblem('range_not_single_value')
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
    if not result.qualifier:
        symbol = re.search(r'(<=|>=|=<|[<>≤≥⩽⩾~≈∼])\s*$', before)
        if symbol:
            result.qualifier = _SYMBOLS[symbol.group(1)]
        else:
            for words, sign in _QUALIFIER_WORDS:
                if re.search(rf'(?:^|[\s(])(?:{words})\s+$', before, re.IGNORECASE):
                    result.qualifier = sign
                    break
    spread = re.match(rf'\s*(?:%|[^\W\d_]{{1,6}}(?:/[^\W\d_]{{1,4}})?)?\s*(±\s*{_MANTISSA})', after)
    if spread:
        result.spread = spread.group(1)
    else:
        bracket = re.match(r'\s*(?:%|[^\W\d_]{1,6}(?:/[^\W\d_]{1,4})?)?\s*([(\[][^)\]]{0,60}\d[^)\]]{0,60}[)\]])', after)
        if bracket:
            result.notes.append(f'followed by {bracket.group(1)}')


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


