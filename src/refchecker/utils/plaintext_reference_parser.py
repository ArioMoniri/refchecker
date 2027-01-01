#!/usr/bin/env python3
"""
Deterministic (no-LLM, no-GROBID) parser for plain-text reference lists.

This is the heuristic fallback used when a bibliography is only available as
rendered text (PDF text extraction, hand-written ``thebibliography`` blocks
without ``\\newblock`` structure, pasted reference lists) and no LLM or GROBID
service is configured.  It is intentionally conservative and every reference
it produces is tagged ``extraction_confidence = 'low'`` so downstream consumers
(reports, UI) can tell heuristic extraction from structured sources.

Two layers:

* :func:`split_reference_entries` - split a bibliography section into single
  reference strings.  Handles ``[12]`` numeric labels, ``[Sch+15]`` alpha
  labels, ``12.`` numbered lists and unnumbered author-year lists.
* :func:`parse_reference_text` - parse one reference string into
  authors / title / venue / year / DOI / arXiv id / URL.  Recognised layouts:

    - Vancouver             ``Author A, Author B. Title. J Example. 2015;10(2):100-5.``
                            (see :mod:`refchecker.utils.vancouver_citation`)
    - quoted title          ``A. Author and B. Author, "Title," in Venue, 2015.``
    - year after authors    ``Ann Author and Bob Author. 2018. Title. Venue.``  (ACL / ACM)
    - parenthesised year    ``Author, A. (2018). Title. Venue.``               (APA)
    - sentence layout       ``Ann Author and Bob Author. Title. Venue, 2018.`` (plain / natbib)
    - comma layout          ``A. Author, Title, Journal 12, 34 (2018).``       (physics)
"""

import re
import unicodedata
from typing import Any, Dict, List, Optional, Tuple

from refchecker.utils.doi_utils import trim_doi
from refchecker.utils.vancouver_citation import (
    VancouverCitation,
    is_author_list, is_group_name, is_journal_before_locator, journal_and_place, parse_vancouver,
    read_fused_citation, space_author_list,
)

EXTRACTION_METHOD = 'plaintext-heuristic'
#: ``layout`` of a citation that gives only the journal, year, volume and pages.
JOURNAL_ONLY_LAYOUT = 'journal-only'

# Below this share of references with a usable title and author the heuristic
# result is considered a failed extraction rather than a reference list.
MIN_ACCEPTABLE_QUALITY = 0.5

_YEAR = r'(?:1[6-9]\d{2}|20\d{2})'
_YEAR_SUFFIX = r'(?:1[6-9]\d{2}|20\d{2})[a-z]?'

_NAME_PARTICLES = {
    'van', 'von', 'de', 'der', 'den', 'del', 'della', 'di', 'da', 'dos', 'das', 'du', 'la', 'le',
    'bin', 'ibn', 'al', 'el', 'ter', 'ten', 'zu', 'zur', 'af', 'av', 'st', 'st.', "'t", 'y', 'e', 'do',
    'jr', 'jr.', 'sr', 'sr.', 'ii', 'iii', 'iv',
}

# Capitalised words that start venue / title fragments, never a personal name.
_NON_NAME_WORDS = {
    'in', 'the', 'a', 'an', 'on', 'of', 'for', 'and', 'to', 'with', 'proceedings', 'proc', 'proc.', 'journal',
    'advances', 'international', 'conference', 'workshop', 'symposium', 'transactions', 'arxiv',
    'technical', 'tech', 'tech.', 'report', 'university', 'press', 'available', 'online', 'url', 'http', 'https',
    'doi', 'vol', 'vol.', 'volume', 'pages', 'pp', 'pp.', 'page', 'no', 'no.', 'chapter', 'ieee', 'acm',
    'springer', 'elsevier', 'corr', 'preprint', 'thesis', 'phd', 'master', 'masters', 'dissertation',
    'association', 'society', 'annual', 'review', 'reviews', 'letters', 'nature', 'science', 'lecture',
    'notes', 'eds', 'eds.', 'ed', 'ed.', 'editor', 'editors', 'edition', 'accessed', 'retrieved', 'see',
    'supplementary', 'appendix', 'figure', 'table', 'section', 'curran', 'associates', 'inc', 'inc.',
    'this', 'we', 'our', 'it', 'they', 'these', 'those', 'there', 'here', 'when', 'where', 'while', 'if',
    'as', 'at', 'by', 'from', 'is', 'are', 'was', 'were', 'be', 'not', 'no', 'all', 'each', 'some',
    'neural', 'machine', 'learning', 'deep', 'computational', 'information', 'processing', 'systems',
    'artificial', 'intelligence', 'computer', 'vision', 'pattern', 'recognition', 'linguistics',
    'research', 'mathematical', 'statistics', 'statistical', 'physical', 'physics', 'communications',
}

_COMBINING_ACCENTS = '´`¨˜ˇ^˘¸˚˙˝¯'

_NAME_WORD_RE = re.compile(
    r"^[A-ZÀ-ÞĀ-ɏ][\wÀ-ɏ'’" + re.escape(_COMBINING_ACCENTS) + r".\-]*$",
    re.UNICODE,
)
_INITIALS_RE = re.compile(r'^(?:[A-ZÀ-Þ]\.?-?){1,4}$')

_SENTENCE_START = r'(?:[A-Z\u00c0-\u00de0-9"\u201c\u2018\'(\[{$<`]|arXiv\b|https?:|doi:|www\.|abs/|eprint\b)'


# ---------------------------------------------------------------------------
# text normalisation
# ---------------------------------------------------------------------------

_LIGATURES = {
    'ﬀ': 'ff', 'ﬁ': 'fi', 'ﬂ': 'fl', 'ﬃ': 'ffi', 'ﬄ': 'ffl', 'ﬅ': 'ft', 'ﬆ': 'st',
    '­': '',  # soft hyphen
    '‐': '-', '‑': '-',
}

# standalone accent characters emitted by PDF text extraction ("Arandjelovi´c")
_SPACING_ACCENTS = {
    '´': '́', '`': '̀', '¨': '̈', '˜': '̃', 'ˇ': '̌',
    '˘': '̆', '¸': '̧', '˚': '̊', '˙': '̇', '˝': '̋',
    '¯': '̄',
}


def normalize_pdf_text(text: str) -> str:
    """Expand ligatures and re-attach spacing accents left behind by PDF extraction."""
    if not text:
        return ''
    for src, dst in _LIGATURES.items():
        if src in text:
            text = text.replace(src, dst)

    def _attach(match):
        accent = _SPACING_ACCENTS.get(match.group(1))
        letter = match.group(2)
        if not accent:
            return match.group(0)
        # dotless i/j take the accent as a regular i/j
        letter = {'ı': 'i', 'ȷ': 'j'}.get(letter, letter)
        return unicodedata.normalize('NFC', letter + accent)

    # "´c" / "¨u" -> accent precedes the letter in pdf text
    text = re.sub(r'([´¨˜ˇ˘¸˚˙˝¯])\s?([A-Za-zıȷ])', _attach, text)
    return text


_KEEP_HYPHEN_PREFIXES = {
    'self', 'non', 'multi', 'cross', 'semi', 'pre', 'post', 'co', 'anti', 'pseudo', 'quasi', 'meta',
    'large', 'small', 'high', 'low', 'long', 'short', 'end', 'real', 'well', 'state', 'open', 'fine',
    'few', 'zero', 'one', 'two', 'three', 'first', 'second', 'multi', 'data', 'text', 'image', 'word',
    'character', 'sentence', 'task', 'domain', 'model', 'human', 'machine', 'time', 'large', 'full',
    'semi', 'sub', 'super', 'all', 'single', 'double', 'bi', 'tri', 'auto', 'encoder', 'sequence',
    'vision', 'language', 'question', 'context', 'knowledge', 'attention', 'transformer', 'graph',
    'level', 'based', 'aware', 'free', 'wise', 'scale', 'shot', 'art', 'supervised', 'trained',
}


def dehyphenate_line_breaks(text: str) -> str:
    """Join words hyphenated across PDF line breaks.

    ``Convolu-\\ntional`` -> ``Convolutional`` but ``self-\\nattention`` keeps its
    hyphen.  Hyphens followed by an uppercase letter or digit (``Lopez-\\nGazpio``,
    ``Semeval-\\n2017``) are compound hyphens and are kept.
    """
    def _join(match):
        before, after = match.group(1), match.group(2)
        if after[0].isupper() or after[0].isdigit() or before[-1].isdigit():
            return before + '-' + after
        if before.isupper() and len(before) > 1:
            return before + '-' + after
        if before.lower() in _KEEP_HYPHEN_PREFIXES or after.lower() in _KEEP_HYPHEN_PREFIXES:
            return before + '-' + after
        return before + after

    return re.sub(r"([A-Za-zÀ-ɏ0-9]+)-[ \t]*\n[ \t]*([A-Za-zÀ-ɏ0-9]+)", _join, text)


def _collapse(text: str) -> str:
    return re.sub(r'\s+', ' ', text).strip()


# ---------------------------------------------------------------------------
# name / author-list recognition
# ---------------------------------------------------------------------------

def _is_initials(token: str) -> bool:
    return bool(_INITIALS_RE.match(token)) and len(token.replace('.', '').replace('-', '')) <= 3


# characters left inside names by broken encodings ("Gy”rgy", "Timoth‚e", "Ond?rej")
_MOJIBAKE_IN_WORD_RE = re.compile(r'(?<=\w)[?‚”„�](?=\w)')
# lowercase elision prefixes: "d’Amato", "d'Avila Garcez", "dell'Orco"
_ELISION_NAME_RE = re.compile(r"^(?:d|l|dall|dell|degli|della)['’][A-ZÀ-Þ][\wÀ-ɏ'’\-]*$")
# lowercase words that never occur inside a personal name
_LOWERCASE_STOPWORDS = {
    'a', 'an', 'the', 'of', 'in', 'on', 'to', 'for', 'and', 'or', 'with', 'by', 'from', 'at', 'as',
    'is', 'are', 'via', 'vs', 'into', 'over', 'using', 'its', 'not', 'how', 'why', 'what', 'we',
    'et', 'al', 'eds', 'ed', 'pp', 'vol', 'no',
}


def _is_name_token(token: str) -> bool:
    low = token.lower().rstrip(',')
    if low in _NAME_PARTICLES:
        return True
    if _is_initials(token):
        return True
    if re.fullmatch(r'[b-z]\.?', token):  # lowercase particle initials: "A. v. d. Oord"
        return True
    token = _MOJIBAKE_IN_WORD_RE.sub('', token)
    if _ELISION_NAME_RE.match(token):
        return True
    if not _NAME_WORD_RE.match(token):
        return False
    return True


def _is_lowercase_name_part(tokens: List[str], index: int) -> bool:
    """``hyuk`` in ``Ki hyuk Sohn`` / ``ri`` in a mangled ``Szepesv ri``.

    Romanised given names are sometimes written with a lowercase second
    syllable.  A short lowercase word is accepted only directly after a
    capitalised (non-initial) name word and never when it is a function word.
    """
    token = tokens[index]
    if index == 0 or not re.fullmatch(r'[a-zß-ÿ]{2,6}', token):
        return False
    if token in _LOWERCASE_STOPWORDS or token in _NON_NAME_WORDS:
        return False
    previous = _MOJIBAKE_IN_WORD_RE.sub('', tokens[index - 1])
    if _is_initials(previous) or not _NAME_WORD_RE.match(previous):
        return False
    if index == len(tokens) - 1:
        # trailing lowercase piece ("Szepesv ri") only for very short fragments
        return len(token) <= 3
    return True


def _is_name_piece(piece: str, allow_initials_only: bool = True) -> bool:
    """True when ``piece`` looks like one person (or one half of ``Surname, Given``)."""
    piece = _MOJIBAKE_IN_WORD_RE.sub('', piece.strip().strip('.').strip())
    piece = re.sub(r'(?<=\w)[?\ufffd](?=\s|$)', '', piece)
    if not piece:
        return False
    if re.fullmatch(r'(?:et\.?\s*al\.?|others|and others)', piece, re.I):
        return True
    tokens = piece.split()
    if not 1 <= len(tokens) <= 6:
        return False
    if re.search(r'\d', piece) or any(ch in piece for ch in ':;()[]"“”/=@'):
        return False
    words = [t for t in tokens if not _is_initials(t) and t.lower() not in _NAME_PARTICLES]
    if not words and not allow_initials_only:
        return False
    lowercase_parts = 0
    for index, token in enumerate(tokens):
        if not _is_name_token(token):
            if lowercase_parts == 0 and _is_lowercase_name_part(tokens, index):
                lowercase_parts += 1
                continue
            return False
    an_surname = words[:1] == ['An'] and len(tokens) == 2 and tokens[1].lower() not in _NON_NAME_WORDS
    if words and words[0].lower().strip('.') in _NON_NAME_WORDS and len(tokens) > 1 and not an_surname:
        return False
    # "An" is a common surname ("An, Yang and Gao, Rui") as well as an article
    if len(words) == 1 and len(tokens) == 1 and words[0].lower().strip('.') in _NON_NAME_WORDS \
            and words[0] != 'An':
        return False
    non_name_hits = sum(1 for w in words if w.lower().strip('.') in _NON_NAME_WORDS)
    if len(words) > 1 and non_name_hits == len(words):
        return False
    if len(words) > 4:
        return False
    return True


def _split_commaless_names(piece: str) -> Optional[List[str]]:
    """Split ``James Bergstra Rémi Bardenet Yoshua Bengio`` into individual names.

    Crossref deposits ACM-style references without commas between author names.
    A run of name tokens is split only when it decomposes exactly into names of
    the form ``Given [Initials...] Surname`` (one full given name, optional
    middle initials, one surname).  Anything else (particles, multi-word given
    names or surnames, odd leftovers) returns ``None`` so the caller keeps the
    text unsplit rather than guessing.
    """
    tokens = _MOJIBAKE_IN_WORD_RE.sub('', piece.strip().strip('.')).split()
    if len(tokens) < 4:
        return None
    names: List[List[str]] = []
    current: List[str] = []
    for token in tokens:
        if token.lower() in _NAME_PARTICLES or not _is_name_token(token):
            return None
        if token.lower().strip('.') in _NON_NAME_WORDS:
            return None
        if _is_initials(token):
            if not current:
                return None  # a name must start with a full given name
            current.append(token)
            continue
        if not current:
            current = [token]
        else:
            current.append(token)
            names.append(current)
            current = []
    if current or len(names) < 2:
        return None
    return [' '.join(name) for name in names]


def _is_commaless_name_run(text: str) -> bool:
    """``Mary Ann Smith John Doe and Bob Lee`` - only name tokens, no separators.

    Used for ``<authors>. <year>. <title>.`` strings: the year fixes the author
    boundary even when the names themselves cannot be split reliably.
    """
    text = text.strip().rstrip('.')
    if ',' in text or ';' in text or not re.search(r'\s(?:and|&)\s', text):
        return False
    tokens = [t for t in text.split() if t not in ('and', '&')]
    if not 2 <= len(tokens) <= 60:
        return False
    if any(t.lower().strip('.') in _NON_NAME_WORDS and t.lower() not in _NAME_PARTICLES for t in tokens):
        return False
    return all(_is_name_token(t) for t in tokens)


def _split_author_pieces(text: str) -> List[str]:
    text = re.sub(r'\s+', ' ', text.strip())
    text = re.sub(r',?\s+(?:and|&)\s+', ', ', text)
    text = text.replace(';', ',')
    return [p.strip() for p in text.split(',') if p.strip()]


def looks_like_author_list(text: str) -> bool:
    """True when ``text`` is plausibly a complete author list (no title words)."""
    text = text.strip().rstrip('.,;: ')
    if not text or len(text) > 1500:
        return False
    text = re.sub(r',?\s*\(?eds?\.?\)?$', '', text, flags=re.I)
    # "John Jumper et al" - et al. without a separating comma
    text = re.sub(r'(?<=[^\s,])\s+(?:et\.?\s*al\.?|and others)$', ', et al', text, flags=re.I)
    pieces = _split_author_pieces(text)
    if not pieces:
        return False
    has_surname = False
    commaless = ',' not in text and ';' not in text
    for piece in pieces:
        if not _is_name_piece(piece):
            # "A B C D and E F" (ACM strings deposited without commas)
            if commaless and _split_commaless_names(piece):
                has_surname = True
                continue
            return False
        stripped = piece.strip('.')
        if not re.fullmatch(r'(?:et\.?\s*al\.?|others)', stripped, re.I):
            tokens = stripped.split()
            if any(not _is_initials(t) and t.lower() not in _NAME_PARTICLES for t in tokens):
                has_surname = True
    return has_surname


def split_author_names(text: str) -> List[str]:
    """Split an author-list string into individual names.

    Handles ``A. Author, B. Author, and C. Author``, ``Author, A., Author, B.``,
    ``Author, Ann, Author, Bob`` (surname-first with full given names) and
    ``Author A, Author B``.  A trailing ``et al.`` is kept as the token ``et al``.
    """
    text = _collapse(text).rstrip('.,;: ')
    text = re.sub(r',?\s*\(?eds?\.?\)?$', '', text, flags=re.I)
    if not text:
        return []
    et_al = False
    et_al_match = re.search(r',?\s*\b(?:et\.?\s*al\.?|and others)\s*$', text, re.I)
    if et_al_match:
        et_al = True
        text = text[:et_al_match.start()].rstrip(' ,')

    semicolon_separated = ';' in text
    if semicolon_separated:
        chunks = [c.strip() for c in re.split(r';|\s+(?:and|&)\s+', text) if c.strip()]
        names = []
        for chunk in chunks:
            chunk = re.sub(r'^(?:and|&)\s+', '', chunk)
            if ',' in chunk:
                last, given = [p.strip() for p in chunk.split(',', 1)]
                names.append(f'{given} {last}'.strip())
            else:
                names.append(chunk)
    else:
        pieces = _split_author_pieces(text)
        names = _merge_surname_first_pieces(pieces, text)
        if ',' not in text and len(pieces) >= 2:
            # comma-less ACM lists: split only when every multi-name run decomposes cleanly
            expanded = []
            for name in names:
                split = _split_commaless_names(name) if len(name.split()) >= 4 else None
                expanded.extend(split or [name])
            names = expanded

    cleaned = []
    for name in names:
        name = re.sub(r'^(?:and|&)\s+', '', name.strip()).strip(' ,;')
        name = re.sub(r'\s+', ' ', name)
        if name and name.lower() not in ('and', 'et al', 'et al.'):
            cleaned.append(name)
    if et_al:
        cleaned.append('et al')
    return cleaned


def _merge_surname_first_pieces(pieces: List[str], original: str) -> List[str]:
    """Merge ``Surname, Given`` comma pairs when the list is written surname-first."""
    if len(pieces) < 2:
        return pieces

    def initials_only(piece):
        tokens = re.sub(r'\.(?!-)', '. ', piece).split()   # "J.P." and "C.-S."
        return bool(tokens) and all(_is_initials(t) for t in tokens)

    def single_word(piece):
        tokens = [t for t in piece.split() if t.lower() not in _NAME_PARTICLES]
        return len(tokens) == 1 and not _is_initials(tokens[0])

    dotted = bool(re.search(r'\b[A-Z]\.', original))

    def given(piece):
        # the list's final period is stripped before splitting: "Parmar, N" -> "N."
        if dotted and re.fullmatch(r'(?:[A-Z\u00c0-\u00de]\.[\s-]*)*[A-Z\u00c0-\u00de]', piece):
            return piece + '.'
        return piece

    # "Author, A., Author, B." - every second piece is initials
    odd_initials = sum(1 for p in pieces[1::2] if initials_only(p))
    even_words = sum(1 for p in pieces[0::2] if not initials_only(p))
    if len(pieces) % 2 == 0 and odd_initials == len(pieces) // 2 and even_words == len(pieces) // 2:
        return [f'{given(pieces[i + 1])} {pieces[i]}' for i in range(0, len(pieces), 2)]
    if odd_initials >= max(1, (len(pieces) // 2) - 1) and odd_initials >= 1 and initials_only(pieces[1]):
        # tolerate a dangling piece (e.g. truncated list)
        merged, i = [], 0
        while i < len(pieces):
            if i + 1 < len(pieces) and initials_only(pieces[i + 1]) and not initials_only(pieces[i]):
                merged.append(f'{given(pieces[i + 1])} {pieces[i]}')
                i += 2
            else:
                merged.append(pieces[i])
                i += 1
        return merged

    # "OpenShunt, Roe, A., Doe, B." - a group before surname-first pairs
    rest = pieces[1:]
    if len(rest) >= 2 and len(rest) % 2 == 0 and all(initials_only(p) for p in rest[1::2]) \
            and not any(_is_initials(t) for p in [pieces[0], *rest[0::2]] for t in p.split()):
        return [pieces[0], *(f'{given(rest[i + 1])} {rest[i]}' for i in range(0, len(rest), 2))]

    # "Roe, Parth, Doe, J. P." - the initials show that the list is surname-first
    if len(pieces) % 2 == 0 and odd_initials and even_words == len(pieces) // 2 \
            and all(initials_only(p) or (single_word(p) and not p.isupper()) for p in pieces[1::2]) \
            and all(single_word(p) for p in pieces[0::2]):
        return [f'{given(pieces[i + 1])} {pieces[i]}' for i in range(0, len(pieces), 2)]

    # "Deng, Li, Li, Jinyu, Huang, Jui-Ting" - surname-first with full given names:
    # an even number of pieces, each a single word (optionally + initial), and the
    # original text uses a comma before "and" *inside* the final pair.
    if len(pieces) % 2 == 0 and len(pieces) >= 2:
        def given_like(piece):
            tokens = piece.split()
            return 1 <= len(tokens) <= 3 and not initials_only(piece)
        all_single_surnames = all(single_word(p) for p in pieces[0::2])
        all_given = all(given_like(p) for p in pieces[1::2])
        multiword_pieces = sum(1 for p in pieces if len(p.split()) > 1)
        if all_single_surnames and all_given and multiword_pieces <= len(pieces) // 2:
            # Distinguish from a list of mononyms / "First Last" names: require that no
            # piece at an even index has more than one word and that the list was not
            # written "First Last, First Last".
            if not any(len(p.split()) > 1 for p in pieces[0::2]):
                first_two = pieces[:2]
                if len(first_two[0].split()) == 1 and (len(pieces) > 2 or re.search(r'^\S+,\s+\S+$', original.strip())):
                    return [f'{pieces[i + 1]} {pieces[i]}' for i in range(0, len(pieces), 2)]
    return pieces


# ---------------------------------------------------------------------------
# identifiers
# ---------------------------------------------------------------------------

# Old Wiley DOIs hold "<...>": 10.5555/(SICI)1097-0258(19980815)17:15<1661::AID-SIM968>3.0.CO;2-2
_DOI_RE = re.compile(r'\b(10\.\d{4,9}/(?:\(SICI\)[^\s"]+|[^\s"<>]+))', re.I)
_ARXIV_NEW_RE = re.compile(r'(?:arxiv[:\s]\s*|arxiv\.org/(?:abs|pdf)/|abs/)(\d{4}\.\d{4,5})(?:v\d+)?', re.I)
_ARXIV_OLD_RE = re.compile(r'(?:arxiv[:\s]\s*|arxiv\.org/(?:abs|pdf)/)([a-z\-]+(?:\.[A-Z]{2})?/\d{7})(?:v\d+)?', re.I)
_URL_RE = re.compile(r'(https?://[^\s<>"]+|www\.[^\s<>"]+)', re.I)


def extract_identifiers(text: str) -> Dict[str, str]:
    """Extract DOI, arXiv id and URL from a reference string."""
    result = {'doi': '', 'arxiv_id': '', 'url': ''}
    # PDF extraction frequently breaks URLs/DOIs across lines ("https://doi. org/10...")
    joined = re.sub(r'(https?://\S*[./\-_])\s+(?=[a-z0-9]\S*[./])', r'\1', text)
    doi_match = _DOI_RE.search(joined)
    if doi_match:
        result['doi'] = trim_doi(doi_match.group(1))
    arxiv_match = _ARXIV_NEW_RE.search(joined) or _ARXIV_OLD_RE.search(joined)
    if arxiv_match:
        result['arxiv_id'] = arxiv_match.group(1)
    url_match = _URL_RE.search(joined)
    if url_match:
        url = url_match.group(1).rstrip('.,;)]}')
        if url.lower().startswith('www.'):
            url = 'http://' + url
        result['url'] = url
    if not result['url']:
        if result['arxiv_id']:
            result['url'] = f"https://arxiv.org/abs/{result['arxiv_id']}"
        elif result['doi']:
            result['url'] = f"https://doi.org/{result['doi']}"
    return result


_VISITED_RE = re.compile(
    r'[(\[]\s*(?:last\s+)?(?:visited|accessed|retrieved)\b[^)\]]{0,40}(?:[)\]]|$)'
    r'|\b(?:last\s+)?(?:visited|accessed|retrieved)\s*(?:on\b|:)\s*[\w ,/.\-]{4,24}$', re.I)


def extract_year(text: str) -> Optional[int]:
    """Pick the publication year from a reference string.

    Preference: parenthesised year, year at the very end, last plausible year.
    Digits belonging to arXiv ids, DOIs, URLs and page ranges are ignored.
    """
    # "(visited on 05/14/2025)", "[accessed 3 May 2024]", "Accessed: 2024-05-03."
    scrubbed = _VISITED_RE.sub(' ', text)
    scrubbed = _URL_RE.sub(' ', scrubbed)
    scrubbed = _DOI_RE.sub(' ', scrubbed)
    scrubbed = re.sub(r'(?:arxiv[:\s]\s*|abs/)\d{4}\.\d{4,5}(?:v\d+)?', ' ', scrubbed, flags=re.I)
    scrubbed = re.sub(r'\b\d{4}\.\d{4,5}\b', ' ', scrubbed)
    scrubbed = re.sub(r'\b\d+\s*[–—-]{1,2}\s*\d+\b', ' ', scrubbed)  # page ranges

    paren = re.findall(r'\((?:[A-Za-z.]+\s+)?(' + _YEAR + r')[a-z]?\)', scrubbed)
    if paren:
        return int(paren[-1])
    end = re.search(r'\b(' + _YEAR + r')[a-z]?\s*[.)\]]*\s*$', scrubbed)
    if end:
        return int(end.group(1))
    candidates = [int(y) for y in re.findall(r'(?<![\d/:.\-])(' + _YEAR + r')[a-z]?(?![\d/:\-])', scrubbed)]
    candidates = [y for y in candidates if 1600 <= y <= 2035]
    if candidates:
        return candidates[-1]
    # A web page often has no other date than the visit.
    return extract_year(_VISITED_RE.sub(lambda m: re.sub(r'(?i)visited|accessed|retrieved', '', m[0]), text)) \
        if _VISITED_RE.search(text) else None


# ---------------------------------------------------------------------------
# single reference parsing
# ---------------------------------------------------------------------------

_MONTH = (r'(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|June?|July?|Aug(?:ust)?|'
          r'Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\.?')


_QUOTE_PAIRS = {'“': '”', '"': '"', '‘': '’', '`': "'", "'": "'"}


def _strip_outer_quotes(title: str) -> str:
    """Drop quotes around the whole title, and keep quoted words inside it.

    ``“Title”`` -> ``Title``; ``“Post-close” haemostasis`` and ``Therapy
    “on demand”`` stay as they are. A quote without its partner is dropped.
    """
    title = title.strip()
    while title:
        first, last = title[0], title[-1]
        if first in _QUOTE_PAIRS:
            close = title.find(_QUOTE_PAIRS[first], 1)
            if close == -1 or close == len(title) - 1:
                title = (title[1:] if close == -1 else title[1:-1]).strip()
                continue
        if last in _QUOTE_PAIRS.values():
            openers = [o for o, c in _QUOTE_PAIRS.items() if c == last]
            if not any(o in title[:-1] for o in openers):
                title = title[:-1].strip()
                continue
        break
    return title


def _clean_title(title: str) -> str:
    title = _collapse(title)
    # a URL glued to the title ("Title https://arxiv.org/abs/..." / "Title. URL https://...")
    title = re.sub(r'\s*(?:\bURL\b|\bAvailable\s+(?:at|from|online)\b|\bRetrieved\s+from\b|\[Online\])?:?\s*'
                   r'(?:https?://|www\.)\S*.*$', '', title, flags=re.I)
    title = re.sub(r'[.,;]?\s*(?:\bURL\b|\bAvailable\s+(?:at|online)\b|\[Online\])\s*:?$', '', title, flags=re.I)
    title = _strip_outer_quotes(title)
    title = re.sub(r'[,.;:]+$', '', title).strip()
    title = _strip_outer_quotes(title)
    # ", 2019" tail left by @misc entries rendered as "Title, 2019."
    title = re.sub(r',\s*' + _YEAR_SUFFIX + r'$', '', title).strip()
    # ", May 2024" / ", December 12, 2023" / ", july" date tails of web references
    title = re.sub(r',\s*' + _MONTH + r'(?:\s+\d{1,2})?(?:,?\s*' + _YEAR_SUFFIX + r')?$', '', title,
                   flags=re.I).strip()
    return title


# APA lists 19 authors, an ellipsis and the last one: "Penchev, I., … Hussenot, L. (2025)"
# (also "...", ". . ." and "?" from broken encodings)
_ELIDED_AUTHORS_RE = re.compile(r',\s*(?:…|\.\s?\.\s?\.|\?)\s*,?\s*(?:(?:&|and)\s+)?(?=[^\W\d_][\w\'’\- ]*,\s+[A-Z]\.)')


def _is_apa_author_list(text: str) -> bool:
    """``roe, parth, & Doe, J. P.`` or ``OpenShunt, Roe, A.`` directly before ``(2025).``

    Used only where a year in parentheses already marks the end of the list, so
    lowercase names and group names may stand in it: at least one
    ``Surname, I.`` pair, and no piece long enough to be a title.
    """
    text = text.strip()
    if len(text) > 1500 or not re.search(r"[^\W\d_][\w'’\-]+,\s+(?:[A-Z]\.?[\s-]*)+(?:,|$|\s*(?:&|and|et)\s)", text):
        return False
    pieces = _split_author_pieces(re.sub(r'\s+et\.?\s*al\.?$', '', text))
    return len(pieces) >= 2 and all(
        len(piece.split()) <= 4 and not re.search(r'\d|[:"“”?!/]|[a-z]{3}\.\s', piece)
        and not any(word.lower().strip('.') in _LOWERCASE_STOPWORDS for word in piece.split() if len(word.strip('.')) > 1)
        for piece in pieces)


def _preclean_citation(body: str) -> str:
    """Repair layout quirks of single citation strings before parsing.

    Only punctuation/spacing is changed; no field content is invented.
    """
    # bullet / list debris before the first author ("*Jian Liu", "-Shu Guo", "1.Li Jiang")
    body = re.sub(r'^(?:[*•\-–]+\s*|\d{1,3}\.(?=[A-Z][a-z])|\d{1,3}\s+(?=[A-Z][a-z]+\s+[A-Z][a-z]+,))', '', body)
    # a pair of quotes wrapping the whole string
    if len(body) > 2 and body[0] in '"“' and body[-1] in '"”' and \
            sum(body.count(q) for q in '"“”') == 2:
        body = body[1:-1].strip()
    # "?Title?." - curly quotes lost to a broken encoding around a title
    body = re.sub(r'(?<=[.:] )\?(?=[A-Z0-9])([^?]{8,}?)\?(?=[.,]\s|[.,]?$)', r'“\1”', body)
    # a broken-encoding "?" ending a name inside an author list ("Kamile? Luko?iut?e, Anna Chen")
    body = re.sub(r'(?<=[a-z])\?(?= [A-Z][\w?\u2019\'\-]+,)', '', body)
    # unbalanced quote wrapping the whole string ('"I. H. Kalyoncuoglu, ...' / '... 2011."')
    for quote in ('"', '“', '”'):
        if body.count(quote) % 2 == 1 and body.count('"') + body.count('“') + body.count('”') == 1:
            if body.startswith(quote):
                body = body[1:].lstrip()
            elif body.endswith(quote):
                body = body[:-1].rstrip()
    # "A. Sahoo and et al." / "X, Y, and et al." -> "A. Sahoo et al."
    body = re.sub(r',?\s+(?:and|&)\s+(et\.?\s*al\b\.?)', r' \1', body, flags=re.I)
    # "Y. et al. Wang." / "Zhenyu et al. Huang." (given name, et al, surname)
    body = re.sub(r'^([A-Z][\w\-]*\.?)\s+et\.?\s*al\.?\s+([A-Z][\w\'’\-]+)\.\s+', r'\1 \2 et al. ', body)
    # formatting tags left in deposited citations ("<i>J Example Stud</i> <b>11</b>")
    body = re.sub(r'</?(?:i|b|em|strong|sub|sup|span|italic|bold)(?:\s[^<>]{0,80})?>', '', body, flags=re.I)
    # "A. Roe; B. C. Doe, Title": semicolons between names that have their initials first
    names = re.match(r"(?:(?:[A-Z]\.[\s-]?)+[A-Z][\w'’\-]+(?:\s[A-Z][\w'’\-]+)?[;,]\s+){2,}", body)
    if names and ';' in names[0]:
        body = names[0].replace(';', ',') + body[names.end():]
    # "Roe, A., et al., Title" -> "Roe, A., et al. Title"
    body = re.sub(r'(\bet\.?\s*al)\.?,\s+(?=["“]?[A-Z][a-z])', r'\1. ', body, count=1)
    # "Roe, A., Doe, B., & al., et. (2025)" (reference managers that read "et al." as a name)
    body = re.sub(r'(?:,|\s)\s*(?:&|and)?\s*al\.?,\s*et\.?(?=\s*\(' + _YEAR + r'|\.\s)', ' et al', body)
    body = _ELIDED_AUTHORS_RE.sub(', ', body)
    body = re.sub(r'(?<=\b[A-Z]\.)&(?=\s?[A-Z])', ' & ', body)
    # version numbers split by text extraction: "Qwen2. 5 technical report" -> "Qwen2.5 technical report"
    body = re.sub(r'\b([A-Za-z][\w\-]*\d)\. (\d{1,2})(?=\s+[a-z])', r'\1.\2', body)
    # missing space after the period that ends the author list ("Andrew Y. Ng.Dynamic pooling")
    def _space(match):
        return match.group(1) + '. ' + match.group(2)
    tokens = body.split(' ')
    for index, token in enumerate(tokens):
        if '/' in token or '@' in token or token.lower().startswith(('www', 'http', 'doi')):
            continue
        tokens[index] = re.sub(r'^([A-Z][a-z]+)\.([A-Z][a-z]{2,})', _space, token)
    return ' '.join(tokens)


def clean_venue(venue: str, year: Optional[int] = None) -> str:
    """Reduce a venue fragment to the venue name (drop year, pages, volume tails)."""
    venue = _collapse(venue)
    # Proceedings with their editors, series and publisher (biblatex "Proceedings of X. CIKM ’21.
    # New York, NY, USA: ACM, Oct. 2021"): the name ends at the first of these.
    if re.match(r'(?:in\s*:?\s+)?(?:\d{4}\s+)?(?:\w+\s+)?proc(?:eedings|\.)', venue, re.I):
        venue = re.split(r"\.\s+(?:Ed(?:ited|s?\.)\s+by\s|[A-Z][\w\-&/ ]{1,20}\s?[’'‘?]\s?\d{2}\b"
                         r"|(?:[A-Z][\w\-]+\s?){1,3},\s[^:.]{2,30}:\s)", venue, 1)[0]
    venue = _URL_RE.sub('', venue)
    venue = re.sub(r'\b(?:(?:doi|DOI)\s*:?\s*10\.\S+|10\.\d{4,9}/\S+)', '', venue)
    venue = re.sub(r'^(?:In|in)\s*:?\s+', '', venue)
    venue = re.sub(r'^(?:Proc\.|Proceedings)\s+of\s+the\s+', 'Proceedings of the ', venue)
    # year tails: ", 2017." / "(2017)" / " 2017"
    venue = re.sub(r'[,.]?\s*\(?\b' + _YEAR_SUFFIX + r'\)?\s*[.,;]*\s*$', '', venue)
    venue = re.sub(r'[.,]\s*' + _YEAR + r'\s*[.,;:]\s*\d+\b.*$', '', venue)    # "Example Lancet, 2010. 375(97): p. 2"
    serial = re.search(r'[.,;]?\s*\b(?:e-?)?(?:ISSN|ISBN)\b.*$', venue, re.I)
    if serial:
        venue = re.sub(r'[,.]?\s*\(?\b' + _YEAR_SUFFIX + r'\)?\s*[.,;]*\s*$', '', venue[:serial.start()])
    # pages / volume tails
    venue = re.sub(r',?\s*\b(?:pages?\b|pp\b\.?|pp?(?=\d))\s*[\d\w]+(?:\s*[–—-]+\s*[\d\w]+)?.*$', '', venue, flags=re.I)
    venue = re.sub(r',?\s*(?:vol(?:ume)?\.?\s*)?\d+\s*(?:\([^)]*\))?\s*[:,]\s*[\w\d]+(?:\s*[–—-]+\s*[\w\d]+)?\s*[.,]*\s*$', '', venue, flags=re.I)
    venue = re.sub(r',?\s*\b(?:vol(?:ume)?\.?|no\.?)\s*\d+.*$', '', venue, flags=re.I)
    venue = re.sub(r',\s*\d+\s*(?:\([^)]*\))?\s*$', '', venue)
    venue = re.sub(r'[,.]?\s*\(?\b' + _YEAR_SUFFIX + r'\)?\s*[.,;]*\s*$', '', venue)
    venue = re.sub(r'[.,]\s*\d+\s*[–—-]{1,2}\s*\d+\s*\.?$', '', venue)
    venue = venue.strip(' ,.;:-(')
    if venue.count('(') > venue.count(')'):
        venue = venue[:venue.rfind('(')].strip(' ,.;:-')
    if year and venue == str(year):
        return ''
    return venue


def _sentence_boundaries(text: str) -> List[int]:
    """Indices just after a sentence-ending period/question/exclamation mark."""
    return [m.end(1) for m in re.finditer(r'([.?!])["”]?\s+(?=' + _SENTENCE_START + r')', text)]


# Venues conventionally written in lowercase, and lowercase venue fragments followed
# by volume/pages ("nature, 596(7873):583-589", "bioRxiv, pages 2024-08").
_LOWERCASE_VENUE_START = re.compile(
    r'(?:bioRxiv|medRxiv|chemRxiv|arXiv|npj\b|eLife\b|iScience\b|ssrn\b|'
    r'[a-z][\w\-]*(?:\s+[\w\-&]+){0,6},\s*(?:\d|pages?\b|pp\.?|vol))'
)


def _lowercase_venue_boundaries(text: str) -> List[int]:
    return [m.end(1) for m in re.finditer(r'([.?!])\s+(?=' + _LOWERCASE_VENUE_START.pattern + r')', text)]


def _find_author_boundary(text: str) -> Tuple[int, bool]:
    """Locate the end of the author list in ``Authors. Title. Venue`` layouts.

    Returns ``(index, found)`` where ``index`` is the offset just after the period
    that ends the author list.
    """
    best_weak = -1
    # titles may start in lowercase ("mT5: ...", "sktime: ...", "\\ell_1 trend filtering"); the
    # period must end a full word, never an initial
    lowercase_title_starts = [m.end(1) for m in re.finditer(
        r'(?<=[a-z\u00df-\u00ff]{2})(\.)\s+(?=[a-z\\])', text)]
    for end in sorted(set(_sentence_boundaries(text)) | set(lowercase_title_starts)):
        prefix = text[:end - 1] if text[end - 1] == '.' else text[:end]
        if text[end - 1] != '.':
            break
        if len(prefix) > 1200:
            break
        if not looks_like_author_list(prefix):
            # a period inside the author list ("Geoffrey E. Hinton") keeps the prefix
            # author-like, so the first non-author-like prefix means we passed the list
            if best_weak >= 0 or not _prefix_may_grow_into_author_list(prefix):
                break
            continue
        tokens = prefix.split()
        last = tokens[-1] if tokens else ''
        if _is_initials(last) and (len(last.replace('.', '')) <= 2 or '.' in last):
            previous = tokens[-2] if len(tokens) >= 2 else ''
            # "M. Doe, H. Alder, Title": the initial belongs to the next name
            comma_form = previous.endswith(',') and not _is_given_first_list(prefix)
            best_weak = end
            if comma_form:
                rest = text[end:].lstrip()
                # "Smith, J. Deep learning" - strong when a non-name follows
                # (a bare initial such as "D" in "C. D. Manning" may still be a name)
                first_sentence = re.split(r'[.?!]\s', rest, 1)[0]
                if not looks_like_author_list(first_sentence) and \
                        not _prefix_may_grow_into_author_list(first_sentence):
                    return end, True
            continue
        if re.search(r'\bet\.?\s*al$', prefix, re.I) or last.lower() in ('others',):
            return end, True
        return end, True
    if best_weak >= 0 and not _is_given_first_list(text[:best_weak]):
        return best_weak, True
    return -1, False


_GIVEN_FIRST_PIECE_RE = re.compile(
    r"^(?:[A-Z\u00c0-\u00de]\.[\s-]*)+(?:(?:van|von|de|del|der|den|la|le|di|da)\s+)*"
    r"[A-Z\u00c0-\u00de][\w'\u2019-]+$"
)


def _is_given_first_list(prefix: str) -> bool:
    """True for ``D. Wecker, M. B. Hastings`` lists (initials precede the surname).

    In that style a prefix ending in an initial ("..., and M.") is never the end
    of the author list, so such a boundary must not be used as a fallback.
    """
    return any(_GIVEN_FIRST_PIECE_RE.match(piece) for piece in _split_author_pieces(prefix))


_JOURNAL_AND_LOCATOR_RE = re.compile(
    r"(?:(?:[A-Z][\w'’\-]*\.\s?){2,}(?:[A-Z]\s)?\d|(?:(?:[A-Z][\w'’\-]*|of|the|and|&|in|for|on)\s){1,9}\d{1,4}(?:\([^)]{1,9}\))?,\s*[\w–\-]+\s*\(" + _YEAR + r'\))')


_JOURNAL_BETWEEN_COMMAS_RE = re.compile(
    r'(?:and\s)?[A-Z][\w\-]*\.?(?:\s(?:[A-Z][\w\-]*\.?|of|the|and|&)){0,7}\s?,\s+(?:' + _YEAR + r',\s+)?[A-Z]?\d{1,4}(?:\(\w+\))?,\s+\w*\d')


def _split_colon_after_authors(body: str) -> Optional[Tuple[str, str, str]]:
    """``Roe, A., Doe, B.: Title. Venue``: authors, title and the rest."""
    match = re.match(r'([^:]{3,1500}?)\s*:\s+(?=\S)', body)
    if not match:
        return None
    head = re.sub(r'\s*\(eds?\.?\)$', '', match.group(1)).strip()
    plain = re.sub(r',?\s+et\.?\s*al\.?$', '', head)
    # Every surname has its initials: "Shunts, Cohorts and Vitamin D: a review" does not.
    pieces = [re.sub(r'\.(?!-)', '. ', piece).split() for piece in _split_author_pieces(plain)]
    initials = [[_is_initials(token) for token in piece] for piece in pieces]
    if len(plain.split()) < 2 or not all(
            any(has) or (i + 1 < len(initials) and all(initials[i + 1])) for i, has in enumerate(initials)) \
            or re.match(r'(?:vitamin|hepatitis|type|group|part|phase|grade|class|section|appendix|chapter)\b', plain, re.I) or not (looks_like_author_list(plain) or _is_apa_author_list(plain)):
        return None
    rest = body[match.end():]
    if _JOURNAL_AND_LOCATOR_RE.match(rest):
        return head, '', rest
    title, venue = _split_title_venue(rest)
    if not venue:
        title = re.sub(r'\s*\(' + _YEAR + r'\)[.\s]*$', '', title)
    return head, title, venue


def _split_comma_authors_sentence_title(body: str) -> Optional[Tuple[str, str, str]]:
    """``A. Roe, B.C. Doe, Title words. Journal 12, 34 (2018)``: authors, title and the rest.

    ``None`` when the title ends at a comma instead (``Title, Phys. Rev. B 41``).
    """
    end = 0
    up_to_comma = re.compile(r'(.+?)\s*,\s+')
    # Not finditer: without a further comma it would search again from every character.
    while match := up_to_comma.match(body, end):
        # "J. L. Roe, J. Example Chem., 2010, 128, 1": a journal, and no title
        if end and _JOURNAL_BETWEEN_COMMAS_RE.match(body[end:]):
            return body[:end].rstrip(', '), '', body[end:]
        names = re.split(r'\s+(?:and|&)\s+', re.sub(r'^(?:and|&)\s+', '', match.group(1)))
        if not all(re.match(r'(?:[A-Z\u00c0-\u00de]\.[\s-]*)+[^\s.]', name) and _is_name_piece(name) for name in names):
            break
        end = match.end()
    if not end:
        return None
    # "Title, Example Lett., 2007, 91, 124102"
    placed = re.match(r'(.{10,}?),\s+([A-Z][^,]{2,90}),\s+' + _YEAR + r',\s+\w{0,3}\d', body[end:])
    if placed:
        return body[:end].rstrip(', '), placed.group(1), placed.group(2)
    title, venue = _split_title_venue(body[end:])
    words = len(re.findall(r'[^\W\d_]{3,}', title))
    if not venue and words >= 5 and re.search(r'[\w)] \(' + _YEAR + r'\)[.\s]*$', title) \
            and not re.search(r',\s+[A-Z]|\d', title[:-8]):      # "Title (2018)"
        return body[:end].rstrip(', '), re.sub(r'\s*\(' + _YEAR + r'\)[.\s]*$', '', title), ''
    last_part = title.rstrip('. ').rsplit(', ', 1)[1:]
    if not venue or not re.search(r'\d', venue) or words < 3 \
            or re.search(r',\s+in:?\s', title) or (last_part and re.match(r'[A-Z]', last_part[0]) and len(last_part[0].split()) <= 3):
        return None
    return body[:end].rstrip(', '), title, venue


def _prefix_may_grow_into_author_list(prefix: str) -> bool:
    """``Y`` / ``Samuel R`` are not yet author lists but may be the start of one."""
    tokens = prefix.replace(',', ' ').split()
    if not tokens or len(tokens) > 12:
        return False
    return all(_is_name_token(t.strip('.')) or t.lower() in ('and', '&') for t in tokens)


def _closing_quote_ends_title(text: str, end: int) -> bool:
    """True when the quote that closes before *end* also ends the title.

    In ``“Post-close” haemostasis using a device`` the quotes mark one word.
    """
    if re.search(r'[.,?!;:]\s*["”’\']{1,2}\s*$', text[:end]) or re.search(r'["”’\'][.,;:]\s*$', text[:end]):
        return True
    return not re.match(r'[a-zß-ÿ]', text[end:]) or bool(re.match(r'in:?\s+[A-Z]', text[end:]))


def _split_title_venue(rest: str) -> Tuple[str, str]:
    """Split ``Title. Venue, year.`` into title and venue."""
    rest = rest.strip()
    if not rest:
        return '', ''
    quoted = re.match(r'^["“‘`]{1,2}(.+?)[,.]?["”’\']{1,2}[,.]?\s*(.*)$', rest)
    if quoted and len(quoted.group(1)) > 5 and _closing_quote_ends_title(rest, quoted.start(2)):
        return quoted.group(1), quoted.group(2)
    boundaries = sorted(set(_sentence_boundaries(rest)) | set(_lowercase_venue_boundaries(rest)))
    for end in boundaries:
        title = rest[:end]
        after = rest[end:].lstrip()
        core = title.rstrip('.?! ')
        if len(core) < 4:
            continue
        # do not cut inside abbreviations such as "vs." / "et al." / single initials
        last_word = core.rsplit(None, 1)[-1]
        if last_word.lower() in ('vs', 'cf', 'e.g', 'i.e', 'etc', 'st', 'dr', 'mr', 'fig', 'no', 'al', 'approx'):
            continue
        if len(last_word) == 1 and last_word.isupper() and not re.match(r'(?:In|arXiv|Proc|CoRR)\b', after):
            # "... of Vitamin D. In Proc" is a title end; "J. Mach." is not a title
            if not re.match(r'[A-Z][a-z]', after):
                continue
        return title, after
    # "Title, In: Proceedings of X" / "Title, in Proc. X" without a sentence break
    in_venue = re.search(r'[,.]\s+In:?\s+(?=[A-Z])', rest)
    if in_venue and in_venue.start() >= 8:
        return rest[:in_venue.start()], rest[in_venue.end():]
    return rest, ''


_ORG_WORDS = re.compile(
    r'\b(?:Institute|Council|Society|Association|Foundation|Inc|Corporation|Corp|Team|Teams|Lab|Labs|'
    r'Laboratory|Organi[sz]ation|Agency|Department|Office|Commission|Administration|Group|Library|'
    r'Academy|Academies|Committee|Board|Bureau|Ministry|Centre|Center|Consortium|Reporter|Times|News|'
    r'Post|Guardian|Journal|Magazine|Wikipedia|Project|Collaboration|Company|Ltd|LLC|GmbH)\b'
)
_VENUE_LIKE_START = re.compile(
    r'^(?:In\b|In:|Proc\b|Proceedings\b|Journal\b|Trans\b|Transactions\b|arXiv\b|CoRR\b|Preprint\b|'
    r'Technical\s+report\b|Tech\.?\s+rep|Available\b|URL\b|https?:|www\.|doi\b|Ph\.?\s?D|Master|Thesis\b|'
    r'Springer\b|Elsevier\b|Wiley\b|MIT\s+Press\b|Cambridge\b|Oxford\b|Springer|[A-Z][\w&.\- ]*\bPress\b|'
    r'Advances\s+in\b|Annual\b|International\b|Conference\b|Workshop\b|Symposium\b|IEEE\b|ACM\b|'
    r'Nature\b|Science\b|Physical\s+Review\b|Communications\b)',
    re.I,
)


def _split_organisation_author(body: str) -> Optional[Tuple[str, str]]:
    """``Org Name. Title. ...`` where the author is an organisation or a web source.

    Accepted only when the first sentence is a short Title-Case name (or carries
    an organisation word) and the second sentence reads like a title rather than
    a venue, so that ``Convex optimization. Cambridge university press, 2004.``
    and title-only strings are left alone.
    """
    match = re.match(r'^(.{2,80}?)\.\s+(?=[A-Z0-9"“‘])', body)
    if not match:
        return None
    head = match.group(1).strip()
    rest = body[match.end():]
    words = head.split()
    if not 1 <= len(words) <= 8 or re.search(r'\d{3,}|[:;"“”]', head):
        return None
    # the sentence after the organisation must look like a title, not a venue / year / URL
    second = re.split(r'(?<=[.?!])\s+', rest, 1)[0]
    if _VENUE_LIKE_START.match(rest) or re.match(r'^\(?' + _YEAR, rest):
        return None
    if len(second.split()) < 3:
        return None
    ends_with_year = bool(re.search(r',\s*' + _YEAR + r'[a-z]?\.?$', second))
    second_core = re.sub(r',?\s*(?:' + _MONTH + r'\s+)?(?:\d{1,2},?\s+)?' + _YEAR + r'[a-z]?\.?$', '', second,
                         flags=re.I)
    if re.search(r'\d+\s*\(\d+\)|\d+:\d+|\bpp\.|\bvol\.', second_core) or \
            (re.search(r'\d', second_core) and len(second_core.split()) <= 3):
        return None
    alpha_words = [w for w in re.findall(r"[A-Za-z][A-Za-z'’\-]*", head)]
    long_words = [w for w in alpha_words if len(w) >= 4 and w.lower() not in ('with', 'from', 'into')]
    title_case = bool(long_words) and all(w[0].isupper() for w in long_words)
    single_token_org = len(words) == 1 and re.fullmatch(r"[A-Z][\w@&.\-]*[A-Za-z]", head) and \
        (re.search(r'[A-Z].*[A-Z]|@', head) or len(head) >= 4)
    if not (title_case or single_token_org):
        return None
    strong = bool(_ORG_WORDS.search(head) or single_token_org)
    if not (strong or (len(words) <= 3 and not ends_with_year)):
        return None
    # "Deep Learning. MIT Press" is a title followed by a publisher, never an organisation author
    if _VENUE_LIKE_START.match(second):
        return None
    return head, rest


def _strip_label(text: str) -> Tuple[str, str]:
    match = re.match(r'^\s*\[([^\]]{1,40})\]\s*', text)
    if match:
        return match.group(1), text[match.end():]
    match = re.match(r'^\s*\(?(\d{1,4})[.)]\s+(?=\S)', text)
    if match:
        return match.group(1), text[match.end():]
    return '', text


def _quotes_hold_title(body: str, start: int, end: int) -> bool:
    """True when the quoted span is the whole title, not words quoted within one."""
    if not _closing_quote_ends_title(body, end + len(body[end:]) - len(body[end:].lstrip())):
        return False
    before = body[:start].rstrip()
    return (not before or before[-1] in '.,:;)]' or looks_like_author_list(before)
            or bool(re.search(_YEAR_SUFFIX + r'$|\\[a-z]{2,20}$', before)))


def _title_and_journal(title: str, venue: str, authors_read: bool) -> Tuple[str, str]:
    """``(title, venue)`` once authors in the title position are passed over.

    An author list, or a short group name, stands there when the list was not
    read to its end: the title is then the next segment. When no further
    title follows, a group name directly before ``Journal. year;volume`` is
    kept after an author list that was read ("Guidelines of the FABLE Study
    Group"), and otherwise there is no title.
    """
    def is_group(text: str) -> bool:
        return is_group_name(text) and len(text.split()) <= 6

    if not (is_author_list(title) or is_group(title)):
        return title, venue
    following, rest = _split_title_venue(venue)
    following = _clean_title(following)
    if rest and not is_author_list(following) and not is_group(following) \
            and re.search(r'[a-z]{3}.*\s.*[a-z]{3}', following):
        return following, rest
    if authors_read and venue and is_group(title) and not re.match(r'(?:and|for|on\s+behalf)\b', title, re.I):
        return title, venue
    return '', venue or title


def parse_reference_text(text: str, strip_label: bool = True) -> Dict[str, Any]:
    """Parse one plain-text reference into structured fields.

    Returns a dict with ``title``, ``authors``, ``year``, ``venue``/``journal``,
    ``doi``, ``arxiv_id``, ``url``, ``raw_text`` and extraction metadata.  Fields
    that cannot be determined are left empty rather than guessed.
    """
    raw = _collapse(normalize_pdf_text(dehyphenate_line_breaks(text or '')))
    label = ''
    body = raw
    if strip_label:
        label, body = _strip_label(raw)
    fused = read_fused_citation(body)
    if not fused:
        body = space_author_list(body)
    elided = bool(_ELIDED_AUTHORS_RE.search(body))
    body = _preclean_citation(body.strip()).strip()

    identifiers = extract_identifiers(body)
    year = extract_year(body)

    authors_text, title, venue = '', '', ''
    layout = ''

    # 0. Vancouver author list ("Alder B, Birch C. Title. J Example. 2015;10:1")
    vancouver = VancouverCitation(fused.authors, fused.title, fused.journal, fused.year) if fused else parse_vancouver(body)
    if vancouver:
        title, venue = vancouver.title, vancouver.journal
        year = vancouver.year or year
        layout = 'vancouver'
    # 0b. "J Example Radiol. 1999 Jun;39(6):467-71": no authors and no title
    place = None if vancouver else journal_and_place(body)
    if place:
        venue, year = place
        layout = JOURNAL_ONLY_LAYOUT

    # 1. quoted title
    quoted = None if layout else re.search(r'["“]\s*(.{4,}?)\s*[,.]?["”]', body) or \
        re.search(r'``\s*(.{4,}?)\s*[,.]?\'\'', body) or \
        re.search(r'(?<![A-Za-z])‘\s*(.{8,}?)\s*[,.]?’(?![A-Za-z])', body)
    if quoted and _quotes_hold_title(body, quoted.start(), quoted.end()):
        candidate_authors = body[:quoted.start()].strip().rstrip(',.: ')
        year_tail = re.search(r'[\s,.(]*\(?' + _YEAR_SUFFIX + r'\)?[.,:]?$', candidate_authors)
        if year_tail and not looks_like_author_list(candidate_authors):
            candidate_authors = candidate_authors[:year_tail.start()].rstrip(',.: ')
        if not candidate_authors or looks_like_author_list(candidate_authors) or len(candidate_authors) < 200:
            authors_text = candidate_authors
            title = quoted.group(1)
            venue = body[quoted.end():].strip(' ,.')
            layout = 'quoted-title'

    # 1b. "Author, A., Author, B.: Title. Venue 9(8), 17–35 (1997)" (Springer)
    if not layout:
        split = _split_colon_after_authors(body)
        if split:
            authors_text, title, venue = split
            layout = 'colon-after-authors'

    # 1c. "Example Health Organization (EHO) (2021). Title."
    org = None if layout else re.match(r'^([^.]{4,90}?)\s*\((' + _YEAR + r')[a-z]?\)[.,:]\s+(\S+(?:\s+\S+){2,})$', body)
    if org and _ORG_WORDS.search(org.group(1)) and not _VENUE_LIKE_START.match(org.group(3)) \
            and all(word[0].isupper() for word in re.findall(r"[^\W\d_][\w'’\-]{3,}", org.group(1)) if word not in ('with', 'from')) \
            and not looks_like_author_list(org.group(1)):
        authors_text, year = org.group(1), int(org.group(2))
        title, venue = _split_title_venue(org.group(3))
        layout = 'organisation-year'

    # 2. "Authors. 2018. Title. Venue" (ACL / ACM) and "Authors (2018). Title." (APA)
    if not layout:
        acl = re.match(r'^(.{2,}?)[.,]\s+\(?(' + _YEAR + r')[a-z]?\)?[.,:]\s+(.+)$', body)
        apa = re.match(r'^(.{2,}?)[.,]?\s*\((' + _YEAR + r')[a-z]?(?:,\s*[A-Za-z]+\.?(?:\s+\d+(?:\s*[–-]\s*(?:[A-Za-z]+\s+)?\d+)?)?)?\)[.,:]?\s+(.+)$', body)
        # APA first: "(2025, October)." would otherwise leave "October)." as the title
        for match in (apa, acl):
            if match and (looks_like_author_list(match.group(1)) or
                          (match is apa and _is_apa_author_list(match.group(1))) or
                          (match is acl and _is_commaless_name_run(match.group(1)))):
                authors_text = match.group(1)
                year = int(match.group(2))
                title, venue = _split_title_venue(match.group(3))
                layout = 'year-after-authors'
                break

    # 3. "Authors. Title. Venue, year."
    split = None if layout else _split_comma_authors_sentence_title(body)
    if split and not split[1]:      # "A. Roe, B. Doe, J. Example Chem., 2010, 128, 1"
        authors_text, title, venue = split
        layout = 'comma-sentence'
    if not layout:
        end, found = _find_author_boundary(body)
        if not found:
            # "A. Sahoo et al. inatk: ..." - "et al." ends the author list even
            # when the title starts in lowercase
            et_al = re.match(r'^(.{2,600}?\bet\.?\s*al)\.\s+(?=\S)', body)
            if et_al and looks_like_author_list(et_al.group(1)):
                end, found = et_al.end(1) + 1, True
        if found:
            authors_text = body[:end].rstrip('. ')
            title, venue = _split_title_venue(body[end:])
            layout = 'sentence'

    # 3b. "A. Author, B. Author, Title. Journal 12, 34 (2018)."
    if not layout:
        if split:
            authors_text, title, venue = split
            layout = 'comma-sentence'

    # 4. comma layout (physics): "A. Author, B. Author, Title, Journal 12, 34 (2018)."
    if not layout:
        pieces = [p.strip() for p in re.split(r',\s+', body)]
        n_authors = 0
        for index, piece in enumerate(pieces):
            candidate = re.sub(r'^(?:and|&)\s+', '', piece)
            sub_pieces = re.split(r'\s+(?:and|&)\s+', candidate)
            if all(_is_name_piece(s) for s in sub_pieces) and \
                    any(not _is_initials(t) for s in sub_pieces for t in s.split()):
                n_authors = index + 1
            else:
                break
        if n_authors and n_authors < len(pieces):
            authors_text = ', '.join(pieces[:n_authors])
            remainder = pieces[n_authors:]
            venue_start = len(remainder)
            for index, piece in enumerate(remainder):
                if re.search(r'\d', piece) or re.match(r'(?:in\s|arXiv|https?:|Proc|Ph\.?D|private comm)', piece, re.I):
                    venue_start = index
                    break
            title = ', '.join(remainder[:venue_start])
            venue = ', '.join(remainder[venue_start:])
            if venue_start == len(remainder) and len(remainder) > 1:
                # no numeric venue found: last piece is the venue/publisher
                title = ', '.join(remainder[:-1])
                venue = remainder[-1]
            layout = 'comma'
            if not _clean_title(title):
                authors_text, title, venue, layout = '', '', '', ''

    # 5. organisation / web-source author: "The Guardian. Article title. https://..., 2025."
    if not layout:
        org = _split_organisation_author(body)
        if org:
            authors_text, rest = org
            title, venue = _split_title_venue(rest)
            layout = 'organisation-author'

    # 6. no recognisable author list: first sentence is the title
    if not layout:
        title, venue = _split_title_venue(body)
        layout = 'title-only'

    title = _clean_title(title)
    if title and layout in ('sentence', 'title-only', 'colon-after-authors') and is_journal_before_locator(title, venue):
        # "Alder B. J Example Radiol. 2015;10:100" names no title.
        title, venue = '', title
    if title:
        title, venue = _title_and_journal(title, venue, bool(vancouver))
    if vancouver:
        authors = vancouver.authors
    elif layout == 'organisation-author':
        # "The Gemma Team and Google" -> two organisations
        authors = [a.strip() for a in re.split(r'\s+(?:and|&)\s+', authors_text) if a.strip()]
    elif layout == 'organisation-year':
        authors = [authors_text]
    else:
        authors = split_author_names(authors_text) if authors_text else []
        if elided and layout == 'year-after-authors' and len(authors) > 1 and authors[-1] != 'et al':
            # The list leaves authors out; without this the count would be read as an error.
            authors.append('et al')
    venue_clean = clean_venue(venue, year)
    if re.fullmatch(r'(?:arXiv|CoRR|abs/[\d.]+|arXiv preprint|preprint)?[\s:,]*', venue_clean or '', re.I) and identifiers['arxiv_id']:
        venue_clean = 'arXiv'

    # Read from digits that run together, so the citation text cannot be asked for them later.
    place = {'cited_volume': fused.volume, 'cited_issue': fused.issue, 'cited_first_page': fused.first_page,
             'cited_last_page': fused.last_page} if fused and fused.volume else {}
    return {
        **place,
        'title': title,
        'authors': authors,
        'year': year,
        'journal': venue_clean,
        'venue': venue_clean,
        'doi': identifiers['doi'],
        'arxiv_id': identifiers['arxiv_id'],
        'url': identifiers['url'],
        'raw_text': raw,
        'label': label,
        'layout': layout,
        'extraction_method': EXTRACTION_METHOD,
        'extraction_confidence': 'low',
    }


# ---------------------------------------------------------------------------
# splitting a bibliography into entries
# ---------------------------------------------------------------------------

_BRACKET_NUM_RE = re.compile(r'(?m)^[ \t]*\[(\d{1,4})\][ \t]*')
_BRACKET_ALPHA_RE = re.compile(r'(?m)^[ \t]*\[([A-Za-z][A-Za-zÀ-ɏ+\-]{0,12}\d{2,4}[a-z]?)\][ \t]*')
_DOT_NUM_RE = re.compile(r'(?m)^[ \t]*(\d{1,4})\.[ \t]+(?=\S)')

_PAREN_NUM_RE = re.compile(r'(?m)^[ \t]*\(?(\d{1,4})\)[ \t]+(?=\S)')

_HEADING_RE = re.compile(r'^\s*(?:references|bibliography|references and notes|literature cited|works cited)\s*:?\s*$', re.I)


def _is_running_noise(line: str) -> bool:
    """Page numbers and similar one-token lines that interrupt a reference list."""
    stripped = line.strip()
    if not stripped:
        return True
    if re.fullmatch(r'\d{1,4}', stripped):
        return True
    if re.fullmatch(r'(?:page\s+)?\d{1,4}\s*(?:of\s+\d{1,4})?', stripped, re.I):
        return True
    return False


def _split_by_matches(text: str, matches) -> List[str]:
    entries = []
    for index, match in enumerate(matches):
        end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        entry = text[match.start():end].strip()
        if entry:
            entries.append(entry)
    return entries


def _sequential_subset(matches) -> list:
    """Keep label matches that continue an increasing 1,2,3... sequence."""
    kept, expected = [], None
    for match in matches:
        number = int(match.group(1))
        if expected is None:
            if number in (0, 1):
                kept.append(match)
                expected = number + 1
            continue
        if number == expected:
            kept.append(match)
            expected += 1
        elif expected < number <= expected + 2:
            # tolerate an occasional missed label
            kept.append(match)
            expected = number + 1
    return kept


def _consecutive_labels(matches, text: str) -> list:
    """Labels n, n+1, ... of a list whose first entry opens *text*, else [].

    Two labels need more, since a wrapped line of one citation can start with
    a number ("... phase\\n2. A trial in ..."): each entry has a year of its
    own, the second one opens with authors, or the list starts at 1 and its
    first entry ends as a sentence does.
    """
    if not matches or text[:matches[0].start()].strip():
        return []
    kept = [matches[0]]
    for match in matches[1:]:
        if int(match.group(1)) == int(kept[-1].group(1)) + 1:
            kept.append(match)
    if len(kept) != 2:
        return kept if len(kept) > 2 else []
    first, second = text[kept[0].end():kept[1].start()].strip(), text[kept[1].end():].strip()
    if (re.search(_YEAR, first) and re.search(_YEAR, second)) or _looks_like_author_start(second.split('\n')[0]) \
            or (int(kept[0].group(1)) == 1 and first.endswith(('.', ')', ']'))):
        return kept
    return []


def _bracket_list_labels(matches, text: str) -> list:
    """Labels "(1)" or "1)" of a numbered list, else [].

    A wrapped issue number ("... Studies, 11\\n(1) pp. 10-20") and an
    enumeration inside one citation look the same. So the first label must
    open the text, all labels are written alike, and most entries have a year
    or open with authors. Text before the first label would be lost otherwise.
    """
    if not matches or text[:matches[0].start()].strip():
        return []
    opened = '(' in matches[0].group(0)
    labels = _sequential_subset([match for match in matches if ('(' in match.group(0)) == opened]) or \
        [match for match in matches if ('(' in match.group(0)) == opened]
    ends = [match.start() for match in labels[1:]] + [len(text)]
    entries = [text[match.end():end].strip() for match, end in zip(labels, ends)]
    citations = sum(1 for entry in entries if re.search(_YEAR, entry) or _looks_like_author_start(entry.split('\n')[0]))
    return labels if citations * 2 > len(entries) else []


def _looks_like_author_start(line: str) -> bool:
    """Does this line begin a new author-year reference?"""
    line = normalize_pdf_text(line.strip())
    if len(line) < 4 or not re.match(r'[A-ZÀ-Þ]', line):
        return False
    first_token = re.split(r'[\s,]', line, 1)[0]
    if first_token.lower().strip('.:') in _NON_NAME_WORDS:
        return False
    # text up to the first sentence boundary (not after a bare initial), year or end of line
    head = line
    for match in re.finditer(r'\.\s+(?=' + _SENTENCE_START + r')|\s\(?' + _YEAR + r'[a-z]?\)?[.,]', line + ' '):
        before = line[:match.start()].split()
        if match.group(0).startswith('.') and before and _is_initials(before[-1]) and len(before[-1]) == 1:
            continue
        head = line[:match.start()]
        break
    head = head.strip().rstrip('-').rstrip('.,;:& ')
    head = re.sub(r',?\s+(?:and|&)$', '', head)
    if not head:
        return False
    # the head may be cut by the line break mid-name; drop a trailing partial piece
    pieces = _split_author_pieces(head)
    if not pieces:
        return False
    checked = pieces if len(pieces) == 1 else pieces[:-1]
    # the first two pieces must be names; later ones may contain oddities such as
    # lowercase particles ("d'Autume", "N. d.") that the name test does not know
    if not all(_is_name_piece(p) for p in checked[:2]):
        return False
    name_like = sum(1 for p in checked if _is_name_piece(p))
    if name_like < 0.6 * len(checked):
        return False
    name_tokens = [t for p in pieces for t in p.split()]
    if len(name_tokens) < 2 and ',' not in line[:len(head) + 2]:
        # a single-word (organisation) author: "Google. Google cloud api ..."
        return bool(re.match(r'[A-Z][A-Za-z]{2,}\.\s+[A-Z]', line)) and len(line) > 30
    return True


def _entry_is_complete(entry_lines: List[str]) -> bool:
    if not entry_lines:
        return True
    text = ' '.join(l.strip() for l in entry_lines)
    last = entry_lines[-1].rstrip()
    if not re.search(r'[.?!)\]]$|\d$|/$', last) and not _URL_RE.search(last):
        return False
    if last.endswith('-'):
        return False
    if not re.search(_YEAR, text) and len(text) < 80:
        return False
    # an author list that has not reached its title yet ("Abadi, M., Barham, P.")
    if looks_like_author_list(text.rstrip('.')):
        return False
    return True


def _split_author_year(text: str) -> List[str]:
    lines = [l for l in text.split('\n')]
    entries: List[List[str]] = []
    current: List[str] = []
    for line in lines:
        if _is_running_noise(line):
            continue
        if current and _entry_is_complete(current) and _looks_like_author_start(line):
            entries.append(current)
            current = [line]
        else:
            current.append(line)
    if current:
        entries.append(current)

    merged: List[str] = []
    for entry_lines in entries:
        entry = '\n'.join(entry_lines).strip()
        if not entry:
            continue
        flat = _collapse(entry)
        if merged and len(flat) < 45 and not re.search(_YEAR, flat):
            merged[-1] = merged[-1] + '\n' + entry
        else:
            merged.append(entry)
    return merged


def split_reference_entries(bibliography_text: str) -> Tuple[List[str], str]:
    """Split a plain-text bibliography into single-reference strings.

    Returns ``(entries, style)`` where ``style`` is one of ``'numeric-bracket'``,
    ``'alpha-bracket'``, ``'numeric-dot'``, ``'numeric-paren'``, ``'author-year'``
    or ``''``.
    """
    if not bibliography_text or not bibliography_text.strip():
        return [], ''
    text = bibliography_text.replace('\r\n', '\n').replace('\r', '\n')
    lines = text.split('\n')
    while lines and (not lines[0].strip() or _HEADING_RE.match(lines[0])):
        lines.pop(0)
    text = '\n'.join(lines)

    numeric = _sequential_subset(list(_BRACKET_NUM_RE.finditer(text)))
    if len(numeric) >= 2:
        return _split_by_matches(text, numeric), 'numeric-bracket'

    # "[1] ... [2] ..." on a single line (text copied without line breaks)
    inline = list(re.finditer(r'\[(\d{1,4})\]\s+', text))
    inline_seq = _sequential_subset(inline)
    if len(inline_seq) >= 3 and len(inline_seq) >= 0.8 * len(inline):
        return _split_by_matches(text, inline_seq), 'numeric-bracket'

    alpha = list(_BRACKET_ALPHA_RE.finditer(text))
    if len(alpha) >= 2:
        return _split_by_matches(text, alpha), 'alpha-bracket'

    # "1. ... 2. ..." and "1) ... 2) ...". Labels of one list have one style.
    for pattern, style in ((_DOT_NUM_RE, 'numeric-dot'), (_PAREN_NUM_RE, 'numeric-paren')):
        labels = list(pattern.finditer(text))
        if style == 'numeric-paren':
            labels = _bracket_list_labels(labels, text)
        numbered = _sequential_subset(labels)
        if len(numbered) < 3:
            numbered = _consecutive_labels(labels, text)
        if numbered:
            return _split_by_matches(text, numbered), style

    entries = _split_author_year(text)
    if len(entries) >= 2:
        return entries, 'author-year'
    if len(numeric) == 1:
        return _split_by_matches(text, numeric), 'numeric-bracket'
    return entries, 'author-year' if entries else ''


def _truncate_trailing_matter(entry: str, typical_length: int = 0) -> str:
    """Cut appendix / page-footer text glued to the last reference of a list."""
    if typical_length and len(entry) > max(2.5 * typical_length, 400):
        # the bibliography end was not detected: keep text up to the first line that
        # closes the reference with its year ("... In CVPR, 2020.")
        consumed = 0
        for line in entry.split('\n'):
            consumed += len(line) + 1
            if re.search(r'\b' + _YEAR_SUFFIX + r'\)?\.\s*$', line) and consumed >= 40:
                return entry[:consumed].strip()
    cut = re.search(r'\n\s*(?:[A-Z]\s+[A-Z][A-Za-z ]{3,60}|Appendix\b.*|Supplementary\b.*|[A-Z]\.\s+[A-Z][A-Za-z -]{3,60})\s*\n', entry)
    if cut and re.search(_YEAR, entry[:cut.start()]):
        return entry[:cut.start()]
    return entry


def is_plausible_reference(ref: Dict[str, Any]) -> bool:
    """Reject fragments that are clearly not bibliographic references."""
    raw = ref.get('raw_text') or ''
    if len(raw) < 15:
        return False
    title = ref.get('title') or ''
    has_identifier = bool(ref.get('doi') or ref.get('arxiv_id') or ref.get('url'))
    if not title and not ref.get('authors'):
        return ref.get('layout') == JOURNAL_ONLY_LAYOUT
    if not ref.get('year') and not has_identifier and not ref.get('authors'):
        return False
    if len(title) > 400:
        return False
    return True


def parse_plaintext_references(bibliography_text: str) -> List[Dict[str, Any]]:
    """Split and parse a plain-text bibliography deterministically.

    Every returned reference carries ``extraction_method='plaintext-heuristic'``
    and ``extraction_confidence='low'``.
    """
    entries, style = split_reference_entries(bibliography_text)
    references: List[Dict[str, Any]] = []
    lengths = sorted(len(e) for e in entries)
    typical_length = lengths[len(lengths) // 2] if lengths else 0
    for index, entry in enumerate(entries):
        if index == len(entries) - 1:
            entry = _truncate_trailing_matter(entry, typical_length if len(entries) >= 4 else 0)
        ref = parse_reference_text(entry)
        if not is_plausible_reference(ref):
            continue
        references.append(_finalize_reference(ref, style))
    return references


def _finalize_reference(ref: Dict[str, Any], style: str) -> Dict[str, Any]:
    """Add the ``type`` / ``list_style`` / ``bibitem_label`` keys shared by all callers."""
    ref['list_style'] = style
    if ref.get('arxiv_id') or 'arxiv.org' in (ref.get('url') or '').lower():
        ref['type'] = 'arxiv'
    elif ref.get('url') or ref.get('doi'):
        ref['type'] = 'non-arxiv'
    else:
        ref['type'] = 'other'
    if ref.get('label'):
        ref['bibitem_label'] = ref['label']
    ref.pop('label', None)
    return ref


def parse_citation_string(text: str) -> Optional[Dict[str, Any]]:
    """Parse ONE raw citation string (no LLM) into a reference dict.

    This is the shared entry point for unnumbered single citations - CSV/JSONL
    datasets, JATS/Crossref ``unstructured`` citations, pasted text - and for the
    entries of a split reference list.  It is used by the checker's
    ``parse_references`` / ``_parse_references_regex`` (CLI, WebUI and bulk paths
    all go through those) and by :mod:`refchecker.utils.bibliography_utils`.

    Fields that cannot be determined are left empty: the result may carry a
    title and no authors (title-only strings) but never placeholder values.
    The result is tagged ``extraction_confidence='low'``.  Returns ``None`` for
    text that is not plausibly a reference (see :func:`is_plausible_reference`).
    """
    if not text or not text.strip():
        return None
    lines = text.strip().split('\n')
    while len(lines) > 1 and (not lines[0].strip() or _HEADING_RE.match(lines[0])):
        lines.pop(0)  # a pasted "References" heading is not an author
    ref = parse_reference_text('\n'.join(lines))
    # prose ("Just a paragraph. No reference list here.") is not a citation:
    # a reference needs a year, an identifier or an author list besides its title
    if not is_plausible_reference(ref):
        return None
    return _finalize_reference(ref, 'single')


def parse_citation_strings(text: str) -> List[Dict[str, Any]]:
    """Split ``text`` into reference strings and parse each with :func:`parse_citation_string`.

    A single unnumbered citation yields one reference; numbered or author-year
    lists are split with :func:`split_reference_entries` first.
    """
    if not text or not text.strip():
        return []
    entries, style = split_reference_entries(text)
    if len(entries) <= 1:
        ref = parse_citation_string(entries[0] if entries else text)
        return [ref] if ref else []
    references = []
    for entry in entries:
        ref = parse_citation_string(entry)
        if ref:
            ref['list_style'] = style
            references.append(ref)
    return references


def is_single_citation(text: str) -> bool:
    """True when ``text`` is one unnumbered citation rather than a reference list."""
    if not text or not text.strip():
        return False
    stripped = text.strip()
    if len(stripped) > 1500:
        return False
    entries, _style = split_reference_entries(stripped)
    return len(entries) <= 1


def plaintext_quality(references: List[Dict[str, Any]]) -> float:
    """Share of references with a usable title and at least one author."""
    if not references:
        return 0.0
    good = 0
    for ref in references:
        title = ref.get('title') or ''
        authors = [a for a in (ref.get('authors') or []) if a and a != 'Unknown Author']
        if title and title != 'Unknown Title' and len(title) >= 8 and authors:
            good += 1
    return good / len(references)
