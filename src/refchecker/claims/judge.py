"""Turning a model answer into a result, by rules in code.

The model proposes; these rules decide. Every quote is searched for in the
passages that were sent. They run again on every cached answer, so a rule
change needs no new call.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .document import Document, sentence_spans
from .labels import (BASIS_ABSTRACT, CONTRADICTED, INCONCLUSIVE, PARTLY_SUPPORTED, R_ABSTRACT_ONLY, R_MIXED_EVIDENCE,
                     R_NO_QUOTE_GIVEN, R_NOT_ADDRESSED, R_QUOTE_NOT_VERIFIED, R_TEXT_TRUNCATED, SUPPORTED)
from .llm_json import numbers_in
from .passages import Passage
from .quotes import find_quote

CONTEXT_CHARS = 300
_CITES_OTHERS = re.compile(
    r'\bet al\b|\[\d{1,3}(?:\s*[,;\u2013-]\s*\d{1,3})*\]|\([A-Z][^()]{1,80}(?:19|20)\d{2}[a-z]?\)|[a-z.,;)][\u00b9\u00b2\u00b3\u2070\u2074-\u2079]+')


def verify_quotes(evidence: Sequence[Dict[str, Any]], passages: Sequence[Passage]) -> Tuple[List[Dict[str, Any]], int]:
    """``(found, dropped)``. A quote under the wrong passage id is looked up in the others."""
    found, dropped = [], 0
    for item in evidence:
        ordered = sorted(passages, key=lambda passage: passage.id != item['passage'])
        for passage in ordered:
            span = find_quote(item['quote'], passage.text)
            if span:
                found.append({'role': item['role'], 'passage_id': passage.id, 'section': passage.section,
                              'start': passage.start + span[0], 'end': passage.start + span[1]})
                break
        else:
            dropped += 1
    return found, dropped


def with_context(found: Sequence[Dict[str, Any]], document: Document) -> List[Dict[str, Any]]:
    """Add the exact wording and at least one sentence on each side."""
    text = document.text
    spans = sentence_spans(text)
    out = []
    for item in found:
        start, end = item['start'], item['end']
        first = next((i for i, (_low, high, _p) in enumerate(spans) if high > start), 0)
        last = next((i for i in range(len(spans) - 1, -1, -1) if spans[i][0] < end), len(spans) - 1)
        low = spans[max(0, first - 1)][0] if spans else 0
        high = spans[min(len(spans) - 1, last + 1)][1] if spans else len(text)
        # At least one full sentence either side, and about CONTEXT_CHARS of it.
        low = min(low, _word_start(text, max(0, start - CONTEXT_CHARS)))
        high = max(high, _word_end(text, min(len(text), end + CONTEXT_CHARS)))
        out.append({**item, 'quote': text[start:end], 'context_before': text[low:start], 'context_after': text[end:high]})
    return out


def _word_start(text: str, position: int) -> int:
    while 0 < position < len(text) and not text[position - 1].isspace():
        position -= 1
    return position


def _word_end(text: str, position: int) -> int:
    while position < len(text) and not text[position].isspace():
        position += 1
    return position


def _sentence_around(document: Document, start: int, end: int) -> str:
    for low, high, _ in sentence_spans(document.text):
        if low <= start < high:
            return document.text[low:max(high, end)]
    return document.text[start:end]


def decide(answer: Dict[str, Any], claim: str, passages: Sequence[Passage], document: Document, basis: str,
           truncated: bool) -> Dict[str, Any]:
    """The result for one validated answer (see docs/CITATION_CHECK.md for the rules)."""
    found, dropped = verify_quotes(answer['evidence'], passages)
    evidence = with_context(found, document)
    roles = {item['role'] for item in evidence}
    verdict, reason = answer['verdict'], None
    missing: Optional[str] = answer['not_covered'] or None
    flags: List[str] = []

    if dropped:
        # One invented quote makes the whole answer unreliable.
        verdict, reason = INCONCLUSIVE, R_QUOTE_NOT_VERIFIED
    elif verdict == SUPPORTED:
        if 'contradicts' in roles:
            verdict, reason = INCONCLUSIVE, R_MIXED_EVIDENCE
        elif 'supports' not in roles:
            verdict, reason = INCONCLUSIVE, R_NO_QUOTE_GIVEN
        elif missing:
            verdict = PARTLY_SUPPORTED
    elif verdict == PARTLY_SUPPORTED:
        if not roles & {'supports', 'qualifies'}:
            verdict, reason = INCONCLUSIVE, R_MIXED_EVIDENCE if roles else R_NO_QUOTE_GIVEN
    elif verdict == CONTRADICTED:
        if 'contradicts' not in roles:
            verdict, reason = INCONCLUSIVE, R_MIXED_EVIDENCE if roles else R_NO_QUOTE_GIVEN
        elif basis == BASIS_ABSTRACT:
            # An abstract leaves out the conditions that would settle it.
            verdict, reason = INCONCLUSIVE, R_ABSTRACT_ONLY
        elif truncated:
            verdict, reason = INCONCLUSIVE, R_TEXT_TRUNCATED
    if verdict == INCONCLUSIVE and reason is None:
        reason = R_ABSTRACT_ONLY if basis == BASIS_ABSTRACT else (R_TEXT_TRUNCATED if truncated else R_NOT_ADDRESSED)
    if verdict == PARTLY_SUPPORTED and not missing:
        flags.append('missing_part_not_named')
    if verdict in (SUPPORTED, PARTLY_SUPPORTED):
        quoted = set()
        for item in evidence:
            quoted |= numbers_in(item['quote'])
        if numbers_in(claim) - quoted:
            flags.append('number_not_in_quote')
    if any(_CITES_OTHERS.search(_sentence_around(document, item['start'], item['end'])) for item in evidence):
        flags.append('secondary_citation')
    return {
        'verdict': verdict, 'reason': reason, 'evidence': evidence, 'dropped_quotes': dropped, 'flags': flags,
        'missing': missing if verdict == PARTLY_SUPPORTED else None, 'model_note': answer['note'] or None,
    }
