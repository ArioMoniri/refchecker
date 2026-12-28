"""Strict reading of the model's JSON answers.

A problem is reported as a short sentence, which is sent back once. Nothing is
repaired by guessing.
"""

from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

from .labels import CONTRADICTED, MODEL_VERDICTS, PARTLY_SUPPORTED, SUPPORTED
from .negation import around, has_negation, reverses, taken_back
from .prompts import EVIDENCE_ROLES, SPLIT_KINDS
from .quotes import LONE_SURROGATE, normalise, word_count

MAX_CLAIMS_PER_SENTENCE = 6
MAX_CLAIM_CHARS = 400


class AnswerError(ValueError):
    """The answer does not have the required form."""


class UnfaithfulClaim(AnswerError):
    """A split claim says something its sentence does not."""


def first_object(text: str) -> Dict[str, Any]:
    """The first complete JSON object in *text*."""
    decoder = json.JSONDecoder()
    text = text or ''
    position = text.find('{')
    while position >= 0:
        try:
            value, _ = decoder.raw_decode(text, position)
        except json.JSONDecodeError:
            position = text.find('{', position + 1)
            continue
        except RecursionError:
            raise AnswerError('it was nested too deeply.') from None
        if isinstance(value, dict):
            return value
        position = text.find('{', position + 1)
    raise AnswerError('it did not contain a complete JSON object.')


# ---------------------------------------------------------------------------
# Faithfulness of a split claim
# ---------------------------------------------------------------------------

_NUMBER = re.compile(r'(?<![A-Za-z\d.])-?\d+(?:[.,]\d+)*')
_COMPARATOR = re.compile(r'<=|>=|[<>\u2264\u2265\u00b1]')
_UNIT_WORDS = ('mg', 'g', 'kg', '\u00b5g', '\u03bcg', 'mcg', 'ng', 'ml', 'l', 'dl', 'mmol', '\u00b5mol', 'nmol', 'mol', 'mm', 'cm', 'km', 'm',
               'nm', 'hz', 'khz', 'mhz', 'ghz', 's', 'ms', 'min', 'h', 'hours', 'hour', 'days', 'day', 'weeks', 'week', 'months',
               'month', 'years', 'year', 'percent', 'points', 'fold', '\u00b0c', 'mmhg', 'kcal', 'kj', 'iu')
_UNIT = re.compile(r'\d\s*(%%|%s)(?![\w])' % '|'.join(sorted((re.escape(u) for u in _UNIT_WORDS), key=len, reverse=True)), re.I)
HEDGES = ('may', 'might', 'could', 'can', 'suggest', 'suggests', 'suggested', 'appear', 'appears', 'appeared', 'seem', 'seems',
          'seemed', 'possible', 'possibly', 'potential', 'potentially', 'probably', 'likely', 'perhaps', 'preliminary', 'some',
          'associated', 'association', 'correlated', 'correlation', 'in mice', 'in rats', 'in vitro', 'in animals',
          'in patients', 'in children', 'in adults', 'in women', 'in men', 'approximately', 'about', 'almost', 'nearly',
          'partially', 'partly', 'often', 'sometimes', 'usually')
_WORD_NUMBERS = {'one': '1', 'two': '2', 'three': '3', 'four': '4', 'five': '5', 'six': '6', 'seven': '7', 'eight': '8',
                 'nine': '9', 'ten': '10'}


def numbers_in(text: str) -> Set[str]:
    """Numbers as compared: thousands commas dropped, sign and decimals kept."""
    plain, _ = normalise(text)
    found = set()
    for match in _NUMBER.finditer(plain):
        value = match.group(0)
        if re.fullmatch(r'-?\d{1,3}(?:,\d{3})+(?:\.\d+)?', value):
            value = value.replace(',', '')
        if value.startswith('-') and match.start() and plain[match.start() - 1] not in ' (=<>:,;[':
            value = value[1:]                      # a range "3-5", not minus five
        found.add(value.rstrip('.,'))
    return found


_ORDERED = re.compile(r'(?<![A-Za-z\d.])(-?\d+(?:[.,]\d+)*)\s*(%%|per\s?cent\b|(?:%s)(?!\w))?' % '|'.join(
    sorted((re.escape(unit) for unit in _UNIT_WORDS), key=len, reverse=True)), re.I)
_SAME_KIND = re.compile(r'\s*(?:,|and|or|to|vs\.?|versus|-)\s*(?:and\s+)?', re.I)


def _number_series(text: str) -> Dict[str, List[str]]:
    """Numbers in reading order, by what they count. "12 and 18%" are two percentages."""
    plain, _ = normalise(text)
    found = [[match.group(1).replace(',', ''), re.sub(r'per\s?cent', '%', (match.group(2) or '').lower()), match.start(), match.end()]
             for match in _ORDERED.finditer(plain)]
    for index in range(len(found) - 2, -1, -1):
        if not found[index][1] and _SAME_KIND.fullmatch(plain, found[index][3], found[index + 1][2]):
            found[index][1] = found[index + 1][1]
    series: Dict[str, List[str]] = {}
    for value, kind, _start, _end in found:
        series.setdefault(kind, []).append(value)
    return series


def numbers_reordered(claim: str, sentence: str) -> bool:
    """*claim* gives numbers of one kind in another order: "18% with alpha and 12% with placebo" for "12% ... 18%"."""
    printed = _number_series(sentence)
    for kind, values in _number_series(claim).items():
        known = [value for value in values if value in printed.get(kind, ())]
        rest = iter(printed.get(kind, ()))
        if len(set(known)) > 1 and not all(value in rest for value in known):
            return True
    return False


def _units(text: str) -> Set[str]:
    return {match.group(1).lower().replace('\u03bc', '\u00b5') for match in _UNIT.finditer(text or '')}


def dropped_negation(claim: str, sentence: str, start: int, end: int) -> bool:
    """*claim* states without a "not" what the clause of ``sentence[start:end]`` negates, before or after those words."""
    governing = f'{around(sentence, start, end)[0]} {sentence[start:end]}'
    if reverses(governing) or taken_back(sentence, start, end):
        return not reverses(claim)             # "adults without diabetes" does not stand in for a lost "not"
    return has_negation(governing) and not has_negation(claim)


def negation_outside(claim: str, sentence: str, start: int, end: int) -> bool:
    """The sentence has a "not" elsewhere, which the claim leaves out. Worth reading, not an error."""
    return has_negation(sentence[:start] + ' ' + sentence[end:]) and not has_negation(claim)


def unfaithful_part(claim: str, sentence: str, context: str, start: int, end: int) -> Optional[str]:
    """What *claim* has that its sentence and context do not, or None. The claim is about ``sentence[start:end]``."""
    allowed = f'{sentence} {context}'
    allowed_numbers = numbers_in(allowed) | {_WORD_NUMBERS[word] for word in re.findall(r'[a-z]+', allowed.lower())
                                             if word in _WORD_NUMBERS}
    extra = sorted(numbers_in(claim) - allowed_numbers)
    if extra:
        return f'the statement has a number that is not in the sentence ({extra[0]}).'
    if _units(claim) - _units(allowed):
        return 'the statement has a unit that is not in the sentence.'
    normalised = allowed.replace('<=', '\u2264').replace('>=', '\u2265')
    for symbol in _COMPARATOR.findall(claim):
        if symbol.replace('<=', '\u2264').replace('>=', '\u2265') not in normalised:
            return 'the statement has a comparison sign that is not in the sentence.'
    if numbers_reordered(claim, sentence):
        return 'the statement has the numbers in another order than the sentence. Keep their order.'
    before, after = around(sentence, start, end)
    if has_negation(claim) and not has_negation(f'{before} {sentence[start:end]} {after}'):
        return 'the statement has a negation that is not in this part of the sentence.'
    if dropped_negation(claim, sentence, start, end):
        return 'the statement dropped a negation. Keep every "not" of the sentence part it comes from.'
    return None


def dropped_hedge(claim: str, sentence: str, start: int, end: int) -> Optional[str]:
    """First hedge of the fixed list that is in the clause and not in the claim."""
    before, after = around(sentence, start, end)
    claim_text, span_text = f' {normalise(claim)[0]} ', f' {normalise(f"{before} {sentence[start:end]} {after}")[0]} '
    for hedge in HEDGES:
        pattern = r'(?<!\w)%s(?!\w)' % re.escape(hedge)
        if re.search(pattern, span_text) and not re.search(pattern, claim_text):
            return hedge
    return None


# ---------------------------------------------------------------------------
# Answers
# ---------------------------------------------------------------------------

def _text(value: Any, name: str, limit: int, required: bool = True) -> str:
    if value is None and not required:
        return ''
    if not isinstance(value, str):
        raise AnswerError(f'"{name}" must be a string.')
    # Half of a surrogate pair (a cut emoji) is valid JSON but cannot be written to a file.
    value = LONE_SURROGATE.sub('\ufffd', value).strip()
    if required and not value:
        raise AnswerError(f'"{name}" is empty.')
    if len(value) > limit:
        if required:
            raise AnswerError(f'"{name}" is longer than {limit} characters.')
        value = value[:limit]
    return value


def read_split(answer: str, sentence: str, context: str, cites: Sequence[str]) -> List[Dict[str, Any]]:
    """Validated claims. Raises :class:`AnswerError`."""
    claims = first_object(answer).get('claims')
    if not isinstance(claims, list) or not claims:
        raise AnswerError('"claims" must be a list with at least one statement.')
    if len(claims) > MAX_CLAIMS_PER_SENTENCE:
        raise AnswerError(f'it had more than {MAX_CLAIMS_PER_SENTENCE} statements.')
    comparable, offsets = normalise(sentence)
    out = []
    for item in claims:
        if not isinstance(item, dict):
            raise AnswerError('each statement must be an object.')
        cite, kind = item.get('cite'), item.get('kind')
        if cite not in cites:
            raise AnswerError(f'"cite" must be one of {", ".join(cites)}.')
        if kind not in SPLIT_KINDS:
            raise AnswerError(f'"kind" must be one of {", ".join(SPLIT_KINDS)}.')
        text = _text(item.get('text'), 'text', MAX_CLAIM_CHARS)
        if word_count(text) < 2:
            raise AnswerError('"text" must be a statement of at least two words.')
        span = _text(item.get('span'), 'span', len(sentence) + 50)
        needle, _ = normalise(span)
        position = comparable.find(needle) if needle else -1
        if position < 0:
            raise AnswerError('"span" was not copied word for word from the sentence.')
        start, end = offsets[position], offsets[position + len(needle) - 1] + 1
        if kind not in ('pointer', 'credit'):
            problem = unfaithful_part(text, sentence, context, start, end)
            if problem:
                raise UnfaithfulClaim(problem)
        out.append({'cite': cite, 'kind': kind, 'text': text, 'start': start, 'end': end})
    return out


def read_judgement(answer: str, passage_ids: Sequence[str]) -> Dict[str, Any]:
    """Validated judgement. Raises :class:`AnswerError`. Unknown keys are ignored."""
    value = first_object(answer)
    verdict = value.get('verdict')
    if verdict not in MODEL_VERDICTS:
        raise AnswerError(f'"verdict" must be one of {", ".join(MODEL_VERDICTS)}.')
    evidence = value.get('evidence')
    if evidence is None:
        evidence = []
    if not isinstance(evidence, list) or len(evidence) > 4:
        raise AnswerError('"evidence" must be a list of at most 4 quotes.')
    rows = []
    for item in evidence:
        if not isinstance(item, dict):
            raise AnswerError('each item in "evidence" must be an object.')
        if item.get('role') not in EVIDENCE_ROLES:
            raise AnswerError(f'"role" must be one of {", ".join(EVIDENCE_ROLES)}.')
        if item.get('passage') not in passage_ids:
            raise AnswerError(f'"passage" must be one of {", ".join(passage_ids)}.')
        rows.append({'passage': item['passage'], 'role': item['role'], 'quote': _text(item.get('quote'), 'quote', 600)})
    if verdict in (SUPPORTED, PARTLY_SUPPORTED, CONTRADICTED) and not rows:
        raise AnswerError(f'"{verdict}" needs at least one quote in "evidence".')
    return {
        'verdict': verdict,
        'evidence': rows,
        'not_covered': _text(value.get('not_covered'), 'not_covered', 300, required=False),
        'note': _text(value.get('note'), 'note', 300, required=False),
    }
