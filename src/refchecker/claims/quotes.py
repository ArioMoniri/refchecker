"""Verbatim quote verification, done by code.

A quote counts as evidence only if it is one contiguous span of the text that
was sent to the model. Differences in white space, line-break hyphens,
ligatures, quotation marks, dashes and letter case are ignored. Nothing else
is: no fuzzy match, no prefix match, and digits, decimal points, signs,
comparators, percent signs and negations must be identical.
"""

from __future__ import annotations

import re
import unicodedata
from typing import List, Optional, Tuple

MIN_QUOTE_WORDS = 5
LONE_SURROGATE = re.compile('[\ud800-\udfff]')

_SINGLE_QUOTES = '\u2018\u2019\u201a\u201b\u2032\u02bc\u0060\u00b4'
_DOUBLE_QUOTES = '\u201c\u201d\u201e\u201f\u2033\u00ab\u00bb'
_DASHES = '\u2010\u2011\u2012\u2013\u2014\u2015\u2212\ufe58\ufe63\uff0d'
_IGNORED = '\u00ad\u200b\u200c\u200d\u2060\ufeff'
_ELLIPSIS = re.compile(r'\u2026|\.\s?\.\s?\.|\[\s*\.\s*\.\s*\.?\s*\]')


def _map_char(char: str) -> str:
    """Comparison form of one character (possibly several characters)."""
    if char in _IGNORED:
        return ''
    if char in _SINGLE_QUOTES:
        return "'"
    if char in _DOUBLE_QUOTES:
        return '"'
    if char in _DASHES:
        return '-'
    decomposition = unicodedata.decomposition(char)
    if decomposition.startswith('<super>'):
        # 10\u00b2 must not compare equal to 102.
        return '^' + unicodedata.normalize('NFKC', char).casefold()
    if decomposition.startswith('<sub>'):
        return '_' + unicodedata.normalize('NFKC', char).casefold()
    return unicodedata.normalize('NFKC', char).casefold()


def normalise(text: str) -> Tuple[str, List[int]]:
    """Comparison form of *text* and, per output character, its source offset."""
    text = text or ''
    out: List[str] = []
    offsets: List[int] = []
    index, length = 0, len(text)
    pending_space: Optional[int] = None
    while index < length:
        char = text[index]
        if (char == '-' or char in '\u2010\u00ad') and out and out[-1].isalpha():
            # A word broken over a line: "mortal-\nity".
            match = re.match(r'[ \t]*\r?\n\s*(?=[^\W\d_])', text[index + 1:index + 40])
            if match and text[index + 1 + match.end()].islower():
                index += 1 + match.end()
                continue
        if char.isspace():
            if out and pending_space is None:
                pending_space = index
            index += 1
            continue
        mapped = _map_char(char)
        # A combining accent belongs to the letter before it.
        if unicodedata.combining(char) and out and pending_space is None:
            composed = unicodedata.normalize('NFC', out[-1] + char)
            if len(composed) == 1:
                out[-1] = composed
                index += 1
                continue
        if mapped:
            if pending_space is not None:
                out.append(' ')
                offsets.append(pending_space)
                pending_space = None
            for piece in mapped:
                out.append(piece)
                offsets.append(index)
        index += 1
    # "^1^2" (two superscript digits) and "^12" are the same printed text.
    joined, positions = [], []
    for position, piece in enumerate(out):
        if piece in '^_' and position >= 2 and out[position - 2] == piece and out[position - 1].isdigit() \
                and position + 1 < len(out) and out[position + 1].isdigit():
            continue
        joined.append(piece)
        positions.append(offsets[position])
    return ''.join(joined), positions


_JOINS = '/:\u00d7'                     # 1/2, 3:1, 5\u00d710^6
_GROUP_BEFORE = re.compile(r'(?<![\d.,])\d{1,3} $')
_GROUP_AFTER = re.compile(r' \d{3}(?!\d)')


def _is_cut(haystack: str, start: int, end: int) -> bool:
    """True when the match begins or ends inside a word or a number."""
    first, last = haystack[start], haystack[end - 1]
    before = haystack[start - 1] if start else ' '
    after = haystack[end] if end < len(haystack) else ' '
    if first.isalnum() and before.isalnum():
        return True
    if last.isalnum() and after.isalnum():
        return True
    if first.isdigit():
        if before in '-<>=\u2264\u2265\u00b1~+^_\u2248' or (before in '.,' and start >= 2 and haystack[start - 2].isdigit()):
            return True
        if before == ' ' and start >= 2 and haystack[start - 2] in '<>=\u2264\u2265\u00b1\u2248':
            return True
        if before in _JOINS and start >= 2 and haystack[start - 2].isdigit():
            return True
        # "1 500": digits grouped by a space are one number.
        if re.match(r'\d{3}(?!\d)', haystack[start:start + 4]) and _GROUP_BEFORE.search(haystack[max(0, start - 5):start]):
            return True
    if last.isdigit():
        following = haystack[end + 1] if end + 1 < len(haystack) else ' '
        if after == '\u00b1' or (after == ' ' and following == '\u00b1') or (after in _JOINS and following.isdigit()):
            return True
        if re.search(r'(?<!\d)\d{1,3}$', haystack[max(0, end - 4):end]) and _GROUP_AFTER.match(haystack, end):
            return True
        if after in '%^\u2030' or (after in '.,' and following.isdigit()):
            return True
        if after == ' ' and following == '%':
            return True
    return False


def word_count(text: str) -> int:
    return len(re.findall(r'\w+(?:[.\'-]\w+)*', text or ''))


def has_ellipsis(quote: str) -> bool:
    return bool(_ELLIPSIS.search(quote or ''))


def strip_outer_quotes(quote: str) -> str:
    """Drop one pair of quotation marks the model put around its answer."""
    quote = (quote or '').strip()
    pairs = {'"': '"', "'": "'", '\u201c': '\u201d', '\u2018': '\u2019'}
    if len(quote) > 2 and pairs.get(quote[0]) == quote[-1]:
        return quote[1:-1].strip()
    return quote


def find_quote(quote: str, text: str) -> Optional[Tuple[int, int]]:
    """``(start, end)`` of *quote* in *text*, or None.

    ``text[start:end]`` is the exact original wording. The quote must have at
    least five words, no ellipsis, and must not begin or end inside a word or
    a number.
    """
    quote = strip_outer_quotes(quote)
    if word_count(quote) < MIN_QUOTE_WORDS or has_ellipsis(quote):
        return None
    needle, _ = normalise(quote)
    haystack, offsets = normalise(text)
    if not needle:
        return None
    position = haystack.find(needle)
    while position >= 0:
        end = position + len(needle)
        if not _is_cut(haystack, position, end):
            return offsets[position], offsets[end - 1] + 1
        position = haystack.find(needle, position + 1)
    return None
