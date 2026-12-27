"""Exact text matching that only ignores layout, never characters that carry meaning.

:func:`fold` maps whitespace, line-end hyphenation, ligatures and dash, quote
and mu variants to one form and remembers where each character came from.
Case, digits, signs, decimal points and superscripts are kept. There is no
fuzzy score and no NFKC (which would turn a superscript into a plain digit).
"""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass
from functools import lru_cache
from typing import List, Tuple

#: Bumped when :func:`fold` changes, together with the verifier version.
NORMALIZER_VERSION = 1

_REMOVED = frozenset('\u00ad\u200b\u200c\u200d\u2060\ufeff')
_MAP = {
    'ﬁ': 'fi', 'ﬂ': 'fl', 'ﬀ': 'ff', 'ﬃ': 'ffi', 'ﬄ': 'ffl', 'ﬅ': 'st', 'ﬆ': 'st',
    '\u00b5': '\u03bc', '\u22c5': '\u00b7', '\u2219': '\u00b7',
    '\u2018': "'", '\u2019': "'", '\u201a': "'", '\u201b': "'",
    '\u201c': '"', '\u201d': '"', '\u201e': '"', '\u201f': '"',
    '\u2010': '-', '\u2011': '-', '\u2012': '-', '\u2013': '-', '\u2014': '-', '\u2212': '-', '\ufe63': '-', '\uff0d': '-',
}
SUPERSCRIPTS = '⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻'


@dataclass
class Folded:
    text: str
    starts: List[int]
    ends: List[int]

    def original_span(self, start: int, end: int) -> Tuple[int, int]:
        """Offsets in the original text of folded characters *start*..*end*."""
        return self.starts[start], self.ends[end - 1]


@lru_cache(maxsize=60_000)
def fold(text: str, *, join_hyphens: bool = True) -> Folded:
    """Fold *text*. With *join_hyphens* a hyphen at a line end between letters is dropped.

    Results are cached and shared: do not change them.
    """
    out: List[str] = []
    starts: List[int] = []
    ends: List[int] = []
    size = len(text)
    i = 0

    def emit(value: str, start: int, end: int) -> None:
        for char in value:
            out.append(char)
            starts.append(start)
            ends.append(end)

    while i < size:
        char = text[i]
        if char in _REMOVED:
            after = i + 1
            if char == '\u00ad':  # soft hyphen before a line break joins the word
                while after < size and text[after].isspace():
                    after += 1
                if '\n' not in text[i:after]:
                    after = i + 1
            i = after
            continue
        if char.isspace():
            after = i
            while after < size and (text[after].isspace() or text[after] in _REMOVED):
                after += 1
            if out and out[-1] != ' ':
                emit(' ', i, after)
            i = after
            continue
        if _MAP.get(char, char) == '-' and out and out[-1].isalpha():
            after = i + 1
            while after < size and text[after].isspace():
                after += 1
            if '\n' in text[i + 1:after] and after < size and text[after].isalpha():
                if not join_hyphens:
                    emit('-', i, after)
                i = after
                continue
        after = i + 1
        while after < size and unicodedata.combining(text[after]):
            after += 1
        value = unicodedata.normalize('NFC', text[i:after]) if after > i + 1 else char
        emit(_MAP.get(value, value), i, after)
        i = after
    if out and out[-1] == ' ':
        out.pop()
        starts.pop()
        ends.pop()
    return Folded(''.join(out), starts, ends)


def _cuts_token(text: str, start: int, end: int) -> bool:
    """True when the match begins or ends inside a word or a number."""
    if start > 0:
        before, first = text[start - 1], text[start]
        if before.isalnum() and first.isalnum() and before not in SUPERSCRIPTS and not (before.isdigit() and first.isalpha()):
            return True
        if first.isdigit() and before in '.,\u00b7' and start > 1 and text[start - 2].isdigit():
            return True
    if end < len(text):
        last, after = text[end - 1], text[end]
        if last.isalnum() and after.isalnum() and after not in SUPERSCRIPTS and not (last.isdigit() and after.isalpha()):
            return True
        if last.isdigit() and after in '.,\u00b7' and end + 1 < len(text) and text[end + 1].isdigit():
            return True
    return False


def find_all(needle: str, haystack: str) -> List[int]:
    """Start offsets of *needle* in *haystack* (both folded) that do not cut a word or number."""
    found: List[int] = []
    if not needle:
        return found
    at = haystack.find(needle)
    while at >= 0:
        if not _cuts_token(haystack, at, at + len(needle)):
            found.append(at)
        at = haystack.find(needle, at + 1)
    return found


def match(needle: str, text: str) -> Tuple[Folded, str, List[int]]:
    """Find *needle* in *text*: ``(folded text, folded needle, offsets)``.

    A word broken at a line end is tried joined first, then with its hyphen
    kept ("dose-response" broken after the hyphen).
    """
    folded = fold(text)
    wanted = fold(needle).text
    offsets = find_all(wanted, folded.text)
    if not offsets:
        kept = fold(text, join_hyphens=False)
        other = fold(needle, join_hyphens=False).text
        offsets = find_all(other, kept.text)
        if offsets:
            return kept, other, offsets
    return folded, wanted, offsets
