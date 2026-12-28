"""Read a printed number from the text around it.

Everything here works on folded text (see :mod:`textmatch`). A form that can
be read in two ways is refused, not guessed.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import List, Tuple

from refchecker.curation import units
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
#: Words that can stand between a comparison and its number: "more than, on average, 5", "above the level of 5".
_FILLER = (r'(?:on average|in total|approximately|approx\.?|about|around|roughly|nearly|almost|circa|ca\.?|an?|the|its|'
           r'level|limit|threshold|value|mean|median|total|average|dose|estimated|of)')
_DISTANT_BOUND = re.compile(rf'(?:\b(?:{_LESS}|{_MORE}) than|\b(?:exceed|surpass)\w*|\b(?:above|over|below|under|beyond)|'
                            rf'\bat (?:least|most)|\bup to)(?:[\s,()\[\]]|\b{_FILLER}(?![^\W\d_]))*$', re.IGNORECASE)
#: "max. 5 mg" and "close to 5 mg" before a number; "5 mg max" and "5 mg upwards" after it.
_LOOSE_LEADING = re.compile(r'(?<!\d)(?<!\d\s)\b(?:max|min)(?:imum|imal)?\.?\s*[:=]?\s*$|\b(?:close|near) to\s*$', re.IGNORECASE)
_TIME_AFTER = re.compile(r'^\s*-?\s*(?:s|sec|min|h|hr|d|wk|mo|y|yr|seconds?|minutes?|hours?|days?|weeks?|months?|years?)\b', re.IGNORECASE)
_NUMBER_WORD = (r'(?:one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|fifteen|twenty|thirty|forty|fifty|hundred)')
_UNIT_WORDS = r'(?:\s*-?\s*(?:%|[^\s\d.,;:()]+))?(?:\s(?:of age|old))?'
_CLAUSE_END = r'(?=\s*(?:[.,;:)\]]|$))'
_TRAILING_BOUNDS = (
    (re.compile(rf'^{_UNIT_WORDS},? or {_MORE}\b(?! than)|^{_UNIT_WORDS},? (?:or|and) (?:above|over|older|up(?! to)|upwards?|beyond)\b(?!\s*[\d<>])|'
                rf'^{_UNIT_WORDS} at (?:the )?least{_CLAUSE_END}|^{_UNIT_WORDS} minimum{_CLAUSE_END}|^\+(?!\s*[\d/])', re.I), '≥'),
    (re.compile(rf'^{_UNIT_WORDS},? or {_LESS}\b(?! than)|^{_UNIT_WORDS},? (?:or|and) (?:below|under|younger)\b(?!\s*[\d<>])|'
                rf'^{_UNIT_WORDS} at (?:the )?most{_CLAUSE_END}|^{_UNIT_WORDS} maximum{_CLAUSE_END}', re.I), '≤'),
)
_LOOSE_TRAILING = re.compile(rf'^[^.;:,()\d]{{0,60}}\b(?:or (?:{_MORE}|{_LESS}|above|below|over|under)\b(?! than)(?!\s*[\d<>])|at (?:the )?(?:most|least)\b)', re.I)
_LIMIT_AFTER = re.compile(r'^(?:\s*-?\s*(?:%|[^\s\d.,;:()]+))?,? (?:max|maximum|minimum|upwards?|onwards?)\b|'
                          r'^\s*-?\s*(?:%|[^\s\d.,;:()]+),? min\b(?!\s?[-⁻^/\d])', re.I)
#: Any of these in the clause of a bound can turn it round: "no animal received more than 5 mg".
_TURNS_ROUND = re.compile(r"\b(?:no(?!\.\s*\d)|not|never|none|neither|nor|nobody|nothing|cannot|without|hardly|rarely|seldom|scarcely|"
                          r"barely|impossible|unable|zero|(?<!\ba )few|fail(?:s|ed|ing)? to|\w+n't)\b|(?<![\w.,/-])0 (?:of|out of|[^\W\d_]{4,})\b", re.I)
#: These forbid or exclude what the bound describes, wherever they stand in the sentence or in the labels of a table cell.
_EXCLUDES = re.compile(r'\b(?:exclu(?:d|si)\w*|ineligib\w*|prohibit\w*|forbid\w*|forbade|avoid\w*|prevent(?:s|ed|ing)?|disallow\w*|'
                       r'contraindicat\w*|banned|barred|reject(?:s|ed|ing)?|unless|whether|rather than|instead of)\b', re.I)
#: "at least 18 years old and had no prior treatment": the negation has its own object and leaves the bound alone.
_OWN_NEGATION = re.compile(r'\band\s+(?:(?:had|have|has|with)\s+no|without)\b', re.I)
_CLAUSE_JOIN = re.compile(r';|\b(?:but|whereas|while|although)\b', re.I)
_CHANGE_WORD = (r'\b(?:increas|decreas|rose|rise|rising|fell|fall|drop|declin|reduc|improv|grew|grow|chang|went|escalat|titrat|'
                r'shift|moved|climb|lowered|rais|worsen|dropp|progress)\w*')
_CHANGE = re.compile(_CHANGE_WORD, re.I)
#: Words and marks that multiply a number: 1.5 million, 12k, 5 dozen.
_SCALE_AFTER = re.compile(
    r'^[⁰¹²³⁴⁵⁶⁷⁸⁹]*(?:\s*(?:,|and|or|to|-)\s*[\d.,]*\d)*(?:\s*-?\s*(?:hundreds?|thousands?|millions?|billions?|trillions?|'
    r'dozens?|lakhs?|crores?|mio|bn|mn)\b|(?-i:k)(?![\w/]))', re.I)
_SCALE_WORDS = r'(?:hundreds|thousands?|millions?|billions?|trillions?|lakhs?|crores?)'
_SCALE_IN_LABEL = re.compile(
    r'(?<![\d.])(?<!\d )(?:×|(?<!\w)[x*])\s*(?:10(?:\^?[+-]?\d+|[⁺⁻]?[⁰¹²³⁴⁵⁶⁷⁸⁹]+)|1(?:,?000)+\b)|'
    r"(?<!per )(?<![\d.] )\b" + _SCALE_WORDS + r"\b|(?<![\d,.])'?0{3}s?\b|\b1,?000s\b", re.I)
#: A bare power of ten counts in a column or row label; in a caption it is usually a P value.
_LABEL_MULTIPLIER = re.compile(
    r'(?<![\d.×xX*])(?<![\d×xX*]\s)\b10\s?\*{1,2}\s?\d{1,2}(?!\d)|'                                       # 10*3/uL
    r'(?<![\w/])(?<!\d\s)(?:[KkMGT]|(?i:thou|mill?|mio|tsd)\.?)\s?/\s?(?:[μunmd]?[lL]\b|mm|cu|cmm)|'            # K/μL
    r'(?:[$€£¥]|\b(?:USD|EUR|GBP))\s?(?:[mMkK]|[mb]n|[bB])(?![^\W\d_])|(?<![^\W\d_])[mk][$€£]|[$€£]\s?1,?000\b')  # $m
_E_IN_LABEL = re.compile(r'(?<![\w.])10?[eE]\+?\d{1,2}(?!\w)')
#: 10 followed by a digit that can be a superscript printed flat, before a unit: 103/mL, 109/L, 10 6 cells/mL.
_FLAT_EXPONENT = r'(?<![\d.,×xX*])(?<![\d×xX*]\s)(?<!per\s)10\s?-?\s?(?:[3-9]|1[0-2])(?!\d)'
#: "per litre" after a multiplier, as "/L", "per L", "L-1" or "·L⁻¹".
_PER_UNIT = r'(?:(?:/|per\b)\s*[^\W\d_]|\u00b7?\s*[^\W\d_]{1,3}\s?(?:\^?-|⁻)\s?[1-3¹²³](?!\w))'
_FLAT_IN_LABEL = re.compile(rf'{_FLAT_EXPONENT}\s*(?:(?:cells|copies)\s*)?{_PER_UNIT}')
_FLAT_ALONE = re.compile(rf',\s*{_FLAT_EXPONENT}\s*$|[(\[]\s*{_FLAT_EXPONENT}\s*(?:[)\]]|[^\W\d_]+\s*(?:/|per\b)|(?:cells|CFU|PFU|copies|IU|U)\b)')
#: 1000/μL multiplies the numbers of a column. "per 1000 animals" and "ANC < 1000/μL" do not.
_THOUSAND_PER = re.compile(rf'(?<![\w.,:/<>≤≥=])(?<!per )(?<![\d/<>≤≥=] )1(?:,?000)+\s*(?:(?:cells|copies)\s*)?{_PER_UNIT}')
#: In a sentence, a multiplier for a number elsewhere stands in brackets or without a number of its own.
_SCALE_IN_SENTENCE = re.compile(rf'(?:\bin|,)\s+(?:hundreds|{_SCALE_WORDS})\b(?!\s+(?:of\b|\d))', re.I)
_POWER_IN_LABEL = re.compile(r'(?<![<>≤≥=\d.×xX*])(?<![<>≤≥=×xX*\d]\s)\b10(?:\^[+-]?\d+|[⁺⁻]?[⁰¹²³⁴⁵⁶⁷⁸⁹]+)')
_TIMES_POWER = re.compile(r'(?:(?<![\w.)])(?<![\w.)] )[×x*]|(?<=[^\W\d_] )×)\s*10(?:\^?[+-]?\d+|[⁺⁻]?[⁰¹²³⁴⁵⁶⁷⁸⁹]+)|'
                          rf'{_POWER_IN_LABEL.pattern}\s*(?:(?:cells|copies)\s*)?{_PER_UNIT}')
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
_SHORT_UNIT = r'(?:%|°\s?[CF]|(?:years|weeks|months|minutes|seconds|percent)\b|[^\W\d_]{1,5}(?:\s?/\s?[^\W\d_]{1,4})?)'
_BRACKET = r'(?:\s*[(\[][^()\[\]]{0,60}[)\]])?'
#: What can stand between the first number of a range and "to": a unit, also with a hyphen, how often, and a remark in brackets.
_RANGE_UNIT = (rf'(?:\s*-?\s*(?:{_SHORT_UNIT}[23²³]?(?:\s?/\s?[^\W\d_]{{1,6}}|\s[^\W\d_]{{1,4}}[⁻^-]\S{{1,2}}){{0,2}}))?'
               rf'(?:\s(?:(?:once |twice )?daily|(?:per|a|every) day|old|of age))?{_BRACKET}')
_ABOUT = (r'(?:(?:about|approximately|approx\.?|around|roughly|circa|ca\.?)\s+)?'
          r'(?:(?:an?\s+|the\s+)?(?:max|min)(?:imum|\.)?\s+(?:dose\s+)?(?:of\s+)?)?[-+<>≤≥~≈]?\s*')
_RANGE_WORD = r'(?:and up to|or up to|up to|to|through|until|till)'
#: A dash, "to", or "increasing to" between the two numbers of a range.
_RANGE_JOIN = rf'(?:(?P<dash>\s?-\s?)|,?\s+(?P<join>{_RANGE_WORD}|{_CHANGE_WORD}\s+(?:up\s+)?to)\s+)'
_JOIN_AFTER = re.compile(rf'{_RANGE_JOIN}{_ABOUT}(?P<number>[\d.,]*\d)')
_JOIN_BEFORE = re.compile(rf'{_RANGE_JOIN}{_ABOUT}$')
#: The longest text between the first number of a range and the dash or the word that joins it to the second.
_RANGE_GAP = 80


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
    #: How a bound was read, and how much text before and after the number that took.
    bound: str = ''                 # symbol | words
    bound_before: int = 0
    bound_after: int = 0


def scale_in_label(text: str, *, caption: bool = False) -> str:
    """The multiplier a label prints for its numbers (``×10³``, ``thousands``), or ''."""
    found = _SCALE_IN_LABEL.search(text) or _LABEL_MULTIPLIER.search(text) or _THOUSAND_PER.search(text)
    if caption and found and found.re is _THOUSAND_PER and not re.search(r'(?:^|[(\[,])\s*$', text[:found.start()]):
        found = None  # "patients with an ANC of 1000/μL" is a value
    if not found and not caption:
        found = _POWER_IN_LABEL.search(text) or _E_IN_LABEL.search(text)
    return found.group(0).strip() if found else ''


def flat_power_in_label(text: str, *, caption: bool = False) -> str:
    """A number such as 103 or 109 that is probably 10³ or 10⁹ with a lost superscript, or ''."""
    found = _FLAT_IN_LABEL.search(text) or (None if caption else _FLAT_ALONE.search(text))
    return found.group(0).strip('()[] ') if found else ''


def multiplier_in_sentence(text: str, *, unit_beside: bool) -> Tuple[str, str]:
    """``(reason, multiplier)`` for a multiplier a sentence prints apart from its number, or two empty strings.

    *text* is the sentence with the digits of the number itself replaced by 0. With *unit_beside* the number has
    a unit of its own, so a multiplier that names another unit, as in "(×10⁹/L)", is not about it.
    """
    for content in re.findall(r'[(\[]([^()\[\]]*)[)\]]', text):
        scale = scale_in_label(content)
        if scale and (not unit_beside or scale == content.strip()):
            return 'scale_not_applied', scale
        flat = flat_power_in_label(f'({content})') if re.search(r'[^\W\d_]', content) else ''
        if flat and not unit_beside:
            return 'ambiguous_exponent', flat
    if unit_beside:
        return '', ''
    found = _SCALE_IN_SENTENCE.search(text) or _TIMES_POWER.search(text) or _LABEL_MULTIPLIER.search(text)
    if found:
        return 'scale_not_applied', found.group(0).strip(', ')
    flat = flat_power_in_label(text, caption=True)
    return ('ambiguous_exponent', flat) if flat else ('', '')


def unit_with_multiplier(text: str) -> str:
    """A multiplier at the start of *text*, as in ``K/μL`` or ``10*3/μL``, or ''."""
    found = _LABEL_MULTIPLIER.match(text.lstrip(' -(['))
    return found.group(0) if found else ''


def bound_can_be_reversed(before: str, after: str, result: Printed, labels: str = '') -> bool:
    """Whether a negation or an exclusion outside the bound itself can turn it round.

    *before* and *after* are the sentence on each side of the number. A negation counts in the same clause;
    a word that excludes or forbids counts in the whole sentence and in *labels*, the labels of a table cell.
    """
    if result.qualifier not in ('<', '>', '≤', '≥'):
        return False
    before, after = before[:len(before) - result.bound_before], after[result.bound_after:]
    if result.bound == 'symbol' and re.search(r'\bp(?:[\s-]?values?)?\s*(?:of|was|is)?\s*$', before, re.I):
        return False  # "did not differ, P > 0.05"
    if _EXCLUDES.search(before) or _EXCLUDES.search(after) or _EXCLUDES.search(labels):
        return True
    after = _OWN_NEGATION.sub('and', after)
    depth = 0
    for index in range(len(before) - 1, -1, -1):  # inside brackets only the bracketed text counts
        if before[index] in ')]':
            depth += 1
        elif before[index] in '([':
            depth -= 1
            if depth < 0:
                before, after = before[index + 1:], re.split(r'[)\]]', after)[0]
                break
    join = re.compile(rf'{_CLAUSE_JOIN.pattern}|[,:()\[\]]', re.I) if result.bound == 'symbol' else _CLAUSE_JOIN
    return bool(_TURNS_ROUND.search(join.split(before)[-1]) or _TURNS_ROUND.search(join.split(after)[0]))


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
    _refuse_range(before, after, text[start:end], result)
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
        if re.search(r'10\^$', before):
            raise NumberProblem('part_of_number')
        if re.search(rf'\b{_NUMBER_WORD}\s+{_RANGE_WORD}\s+{_ABOUT}$', before, re.I):
            raise NumberProblem('range_not_single_value')
        if re.search(rf'\bbetween\s+{_ABOUT}[\d.,]*\d(?:{_RANGE_UNIT}|[^\d.;]{{0,40}})\s+and\s+{_ABOUT}$', before, re.I):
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
    if re.search(rf'\bbetween\s+{_ABOUT}$', before, re.I) and re.match(
            rf'(?:{_RANGE_UNIT}|[^\d.;]{{0,40}})\s+and\s+{_ABOUT}[\d.]', after):
        raise NumberProblem('range_not_single_value')
    if re.match(r'\s+10\s?(?:[3-9]|1[0-2])\s?/\s?[^\W\d_]', after):  # 5 109/L
        raise NumberProblem('ambiguous_exponent')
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


def _joins_a_range(unit: str, rest: str, dash: str, number: str, join: str) -> bool:
    """Whether the text *unit* between a number and a dash or joining word leaves the two numbers one range.

    *number* is the second number and *rest* the text after it. True for no text, for a unit, and for any text
    that is repeated after the second number ("5 tablets-10 tablets"). "24 COVID-19 patients" is not a range.
    """
    raised = unit[:1] in tuple(SUPERSCRIPTS)
    unit = re.sub(rf'^[{SUPERSCRIPTS}]*\s*±\s*{_MANTISSA}|^[{SUPERSCRIPTS}]+', '', unit)
    unit = re.sub(r'\s*[(\[][^()\[\]]*[)\]]\s*$', '', unit).strip(' -')
    if not unit:
        return True
    if re.search(r'[;,:()]|\.\s', unit):
        return False
    stem = re.escape(re.sub(r'(?<=[^\W\d_]{3})s$', '', unit))
    if re.match(rf'\s*-?\s*{stem}s?(?![^\W\d_])', rest):
        return True
    if not dash:
        if join == 'up to' and re.match(r'\s*(?:times|doses|occasions)\b', rest):
            return False  # "5 mg up to 3 times daily"
        return not raised and bool(re.fullmatch(_RANGE_UNIT, f' {unit}'))  # "10⁶ cells to 5 animals"
    if not dash.endswith(' ') and re.fullmatch('[1-4]', number) and unit[-1].isalpha():
        return False  # an exponent, as in "5 mg kg-1"
    unit = re.sub(r'\s(?:(?:(?:once |twice )?daily)|old|of age)$', '', unit)
    return units.parse_unit(unit) is not None or dash == ' - ' and bool(re.fullmatch(_SHORT_UNIT, unit))


def _refuse_range(before: str, after: str, number: str, result: Printed) -> None:
    """Refuse a number that is one end of a range, on either side, with the unit printed once or twice."""
    for found in _JOIN_AFTER.finditer(after[:_RANGE_GAP]):
        rest = after[found.end():]
        if _joins_a_range(after[:found.start()], rest, found.group('dash') or '', found.group('number'), found.group('join') or ''):
            if found.group('dash'):
                raise NumberProblem('range_not_single_value')
            origin = re.search(rf'\bfrom\s+{_ABOUT}$', before)
            _change_or_range(before[:origin.start()] if origin else before, bool(origin), result, found.group('join'))
            break
    left = before
    if number.startswith('-') and re.search(r'[^\W_]\s?$|%\s?$', before):  # "5 mg-10 mg" quoted as "-10"
        left += '-'
    joined = _JOIN_BEFORE.search(left[-_RANGE_GAP:])
    if not joined:
        return
    left = left[:len(left) - (len(left[-_RANGE_GAP:]) - joined.start())]
    for found in reversed(list(re.finditer(r'(?<![\w.])[\d.,]*\d', left[-_RANGE_GAP:]))):
        start = len(left) - len(left[-_RANGE_GAP:]) + found.start()
        unit = left[start + len(found.group(0)):]
        if _joins_a_range(unit, after, joined.group('dash') or '', number.lstrip('+-'), joined.group('join') or ''):
            if joined.group('dash'):
                raise NumberProblem('range_not_single_value')
            origin = re.search(rf'\bfrom\s+{_ABOUT}$', left[:start])
            _change_or_range(left[:origin.start()] if origin else left[:start], bool(origin), result, joined.group('join'))
            break


def _change_or_range(earlier: str, starts_with_from: bool, result: Printed, join: str) -> None:
    """``from 3 to 5`` is two values after a verb of change, and a range otherwise."""
    clause = re.split(r'[.;:]\s', earlier)[-1]
    if not starts_with_from or join not in ('to', 'through') or re.search(r'\brang', clause) or not _CHANGE.search(clause):
        raise NumberProblem('range_not_single_value')
    result.notes.append('one end of a change printed as "from ... to ..."')


def _read_bound(before: str, after: str, result: Printed) -> None:
    """Set the sign of a bound printed in symbols or words. A bound no rule reads is refused."""
    symbol = re.search(r'(<=|>=|=<|[<>≤≥⩽⩾~≈∼])\s*$', before)
    lead = before[:symbol.start()] if symbol else before
    signs = [result.qualifier] if result.qualifier else [_SYMBOLS[symbol.group(1)]] if symbol else []
    # Commas, brackets and full stops end the phrase that can hold a bound.
    phrase = re.split(r'[.;:,]\s*(?=\S)|[()\[\]]', lead)[-1]
    rest = phrase
    if signs:
        result.bound, result.bound_before = 'symbol', len(before) - len(lead)
    for pattern, sign in _QUALIFIER_WORDS:
        found = pattern.search(phrase)
        if found:
            signs.append(sign)
            rest = phrase[:found.start()]
            result.bound, result.bound_before = 'words', len(before) - len(lead) + len(phrase) - found.start()
            break
    # "over 3 days" is a duration in one paper and a bound in the next.
    if re.search(r'\b(?:over|under)\s+$', phrase, re.I) and _TIME_AFTER.match(after):
        raise NumberProblem('bound_not_clear')
    if _TIMES_MORE.search(lead) or not signs and _HALF_BOUND.search(lead):
        raise NumberProblem('bound_not_clear')
    near = ' '.join(rest.split()[-6:])
    if _COMPARISON.search(near) or signs and re.search(rf'{_NOT}(?:\s+\w+)?\s*$', near, re.I):
        raise NumberProblem('bound_not_clear')
    if _DISTANT_BOUND.search(lead[:len(lead) - len(phrase) + len(rest)]) or _LOOSE_LEADING.search(lead):
        raise NumberProblem('bound_not_clear')
    trailing = next(((sign, found.end()) for pattern, sign in _TRAILING_BOUNDS for found in [pattern.search(after)] if found), None)
    if trailing:
        signs.append(trailing[0])
        result.bound, result.bound_after = result.bound or 'words', trailing[1]
    elif _LOOSE_TRAILING.search(after) or _LIMIT_AFTER.search(after):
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


