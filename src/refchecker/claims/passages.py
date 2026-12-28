"""Selection of the source passages sent to the model (deterministic, standard library).

Okapi BM25 over sentence-aligned chunks. The same source, claim and parameters
always give the same passages in the same order with the same scores.
"""

from __future__ import annotations

import math
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

from .document import Document, build_sentences

K1 = 1.5
B = 0.75
NUMBER_BONUS = 0.5
CHUNK_CHARS = 900
TOP_PASSAGES = 6
MAX_PASSAGE_CHARS = 9000

#: Recorded in the cache key and the export.
PARAMETERS = {'k1': K1, 'b': B, 'number_bonus': NUMBER_BONUS, 'chunk_chars': CHUNK_CHARS, 'top': TOP_PASSAGES,
              'max_chars': MAX_PASSAGE_CHARS}

_TOKEN = re.compile(r'[^\W_]+(?:[.\-][^\W_]+)*')
# "no", "not", "nor" and "without" are kept: they carry meaning.
_STOP = frozenset((
    'a an the of in on at to for from by with as and or but if then than that this these those is are was were be been '
    'being it its their there they them he she his her we our us you your i which who whom whose what when where how why '
    'do does did done has have had having can could may might will would shall should also such into onto over under about '
    'between among during after before more most some any all both each other others very only same so too up down out off '
    'one two via per et al using used use based however thus therefore while although because since').split())
_KEEP_SECTIONS = ('result', 'finding', 'conclusion', 'discussion and conclusion')


@dataclass(frozen=True)
class Passage:
    id: str
    start: int
    end: int
    section: Optional[str]
    score: float
    text: str


def tokens(text: str) -> List[str]:
    out = []
    for match in _TOKEN.finditer(unicodedata.normalize('NFKC', text or '').casefold()):
        word = match.group(0)
        if word in _STOP:
            continue
        if len(word) > 4 and word.isalpha() and word.endswith('s') and not word.endswith(('ss', 'us', 'is')):
            word = word[:-2] if word.endswith(('ches', 'shes', 'xes', 'sses')) else word[:-1]
        out.append(word)
    return out


def _is_number(token: str) -> bool:
    return token[0].isdigit()


def chunks(document: Document) -> List[Tuple[int, int, Optional[str]]]:
    """``(start, end, section)``: whole sentences, one sentence of overlap, never across a section."""
    sentences = build_sentences(document)
    marks = document.sections
    out: List[Tuple[int, int, Optional[str]]] = []
    current: List[Any] = []
    current_section: Optional[str] = None
    pointer, section = 0, None

    def flush() -> None:
        if current:
            out.append((current[0].start, current[-1].end, current_section))

    heading_starts = {start for start, _ in marks}
    for sentence in sentences:
        while pointer < len(marks) and marks[pointer][0] <= sentence.start:
            section = marks[pointer][1]
            pointer += 1
        if sentence.start in heading_starts:
            flush()
            current = []
            current_section = section
            continue
        if current and (section != current_section or sentence.end - current[0].start > CHUNK_CHARS):
            flush()
            overlap = current[-1]
            keep = section == current_section and sentence.end - overlap.start <= CHUNK_CHARS and len(current) > 1
            current = [overlap] if keep else []
        current_section = section
        if sentence.end - sentence.start > CHUNK_CHARS * 2:
            # A run without full stops (a list, a table read as text): cut at white space.
            flush()
            current = []
            position = sentence.start
            while position < sentence.end:
                stop = min(sentence.end, position + CHUNK_CHARS)
                if stop < sentence.end:
                    space = document.text.rfind(' ', position + CHUNK_CHARS // 2, stop)
                    stop = space if space > 0 else stop
                out.append((position, stop, section))
                position = stop + 1 if stop < sentence.end else stop
            continue
        current.append(sentence)
    flush()
    return out


class PassageIndex:
    """BM25 index over one source; build once, query for each claim."""

    def __init__(self, document: Document):
        self.document = document
        self.spans = chunks(document)
        self._counts = [Counter(tokens(document.text[start:end])) for start, end, _ in self.spans]
        self._lengths = [sum(count.values()) for count in self._counts]
        self._average = (sum(self._lengths) / len(self._lengths)) if self._lengths else 0.0
        self._frequency: Counter = Counter()
        for count in self._counts:
            self._frequency.update(count.keys())

    @property
    def total(self) -> int:
        return len(self.spans)

    def _score(self, query: Sequence[str], index: int) -> float:
        counts, length = self._counts[index], self._lengths[index]
        n = len(self.spans)
        score = 0.0
        for term in query:
            frequency = counts.get(term, 0)
            if not frequency:
                continue
            seen = self._frequency[term]
            idf = math.log(1 + (n - seen + 0.5) / (seen + 0.5))
            score += idf * frequency * (K1 + 1) / (frequency + K1 * (1 - B + B * length / (self._average or 1.0)))
            if _is_number(term):
                score += NUMBER_BONUS * idf
        return round(score, 6)

    def select(self, claim: str) -> List[Passage]:
        """The passages for *claim* in source order; empty when none shares a content word."""
        query = sorted(set(tokens(claim)))
        words = {term for term in query if not _is_number(term)}
        scored = []
        for index in range(len(self.spans)):
            if words and not any(term in self._counts[index] for term in words):
                continue
            score = self._score(query, index)
            if score > 0:
                scored.append((-score, self.spans[index][0], index))
        if not scored:
            return []
        scored.sort()
        chosen: List[int] = []
        used = 0

        def take(index: int) -> None:
            nonlocal used
            size = self.spans[index][1] - self.spans[index][0]
            if index not in chosen and used + size <= MAX_PASSAGE_CHARS:
                chosen.append(index)
                used += size

        ranked = [index for _, _, index in scored]
        for index in ranked[:TOP_PASSAGES]:
            take(index)
        for wanted in (('abstract', 'summary'), _KEEP_SECTIONS):
            for index in ranked:
                name = self.spans[index][2] or ''
                if name.startswith(wanted):
                    take(index)
                    break
        scores = {index: -negative for negative, _, index in scored}
        out = []
        for number, index in enumerate(sorted(chosen), 1):
            start, end, section = self.spans[index]
            out.append(Passage(f'P{number}', start, end, section, scores[index], self.document.text[start:end]))
        return out


def content_words(text: str) -> Set[str]:
    return {token for token in tokens(text) if len(token) > 2 and not _is_number(token)}


def describe(passages: Sequence[Passage]) -> List[Dict[str, Any]]:
    return [{'id': p.id, 'start': p.start, 'end': p.end, 'section': p.section, 'score': p.score} for p in passages]
