"""The text of a cited work: where it came from, how complete it is, and
whether it is the cited work at all.

Retrieval itself is ``refchecker.utils.reference_fulltext`` (open access only).
"""

from __future__ import annotations

import hashlib
import logging
import re
import threading
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Collection, Dict, List, Optional, Tuple

from .document import MAX_PDF_PAGES, Document, PdfReaderMissing, TooManyPages, document_from_pdf, document_from_text
from .labels import (BASIS_ABSTRACT, BASIS_FULL, BASIS_TRUNCATED, BASIS_UPLOAD, R_NO_SOURCE_TEXT,
                     R_SOURCE_IDENTITY, R_SOURCE_PAYWALLED, R_SOURCE_REFUSED, R_SOURCE_TOO_SHORT,
                     R_SOURCE_UNAVAILABLE, R_SOURCE_UNREADABLE)
from .markers import _surnames, cited_fields, fold
from .passages import PassageIndex, content_words
from .versions import RULES_VERSION, SEGMENT_VERSION

logger = logging.getLogger(__name__)

MAX_UPLOAD_BYTES = 50 * 1024 * 1024
MAX_UPLOAD_PAGES = MAX_PDF_PAGES
#: PDFs read at the same time, and how long a further one waits for its turn.
_READERS = threading.BoundedSemaphore(2)
_READER_WAIT = 60
MIN_FULLTEXT_CHARS = 1500
MIN_ABSTRACT_CHARS = 80
#: Stored abstracts are cut at this length by utils/enrichment.py.
STORED_ABSTRACT_CAP = 1500

#: Outcomes of the retrieval layer -> reason shown for the claim.
_FAILURES = {
    'paywalled': R_SOURCE_PAYWALLED, 'not_open_access': R_SOURCE_PAYWALLED,
    'refused': R_SOURCE_REFUSED, 'blocked': R_SOURCE_REFUSED,
    'unreadable': R_SOURCE_UNREADABLE, 'no_text': R_SOURCE_UNREADABLE,
    'too_short': R_SOURCE_TOO_SHORT,
    'timeout': R_SOURCE_UNAVAILABLE, 'server_error': R_SOURCE_UNAVAILABLE, 'rate_limited': R_SOURCE_UNAVAILABLE,
    'network_error': R_SOURCE_UNAVAILABLE, 'unavailable': R_SOURCE_UNAVAILABLE,
}


class UploadError(ValueError):
    """An uploaded file that cannot be used; the message is shown to the user."""


@dataclass
class Source:
    basis: Optional[str]                    # labels.BASIS_* or None
    reason: Optional[str] = None            # why there is no usable text
    document: Optional[Document] = None
    sha256: Optional[str] = None
    chars: int = 0
    pages: Optional[int] = None
    truncated: bool = False
    origin: Optional[str] = None            # label given by the retrieval layer
    url: Optional[str] = None
    version: Optional[str] = None
    retrieved_at: Optional[str] = None
    identity: Optional[str] = None          # 'title' | 'identifier' | 'confirmed_by_user' | 'not_applicable' | 'mismatch'
    flags: List[str] = field(default_factory=list)
    _index: Optional[PassageIndex] = None
    _lock: Any = field(default_factory=threading.Lock, repr=False)

    @property
    def usable(self) -> bool:
        return self.basis is not None and self.reason is None and self.document is not None

    @property
    def index(self) -> PassageIndex:
        with self._lock:
            if self._index is None:
                self._index = PassageIndex(self.document)
            return self._index

    def public(self) -> Dict[str, Any]:
        """The record written to results and exports; None means "not recorded"."""
        return {
            'kind': self.basis, 'origin': self.origin, 'url': self.url, 'version': self.version,
            'sha256': self.sha256, 'chars': self.chars or None, 'pages': self.pages, 'truncated': self.truncated,
            'retrieved_at': self.retrieved_at, 'identity': self.identity, 'reason': self.reason,
        }


def utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace('+00:00', 'Z')


# ---------------------------------------------------------------------------
# Is this the cited work?
# ---------------------------------------------------------------------------

def _identifiers(reference: Dict[str, Any]) -> List[str]:
    fields = cited_fields(reference)
    found = []
    for row in (fields, reference):
        doi = re.sub(r'^(?:https?://(?:dx\.)?doi\.org/|doi:\s*)', '', str(row.get('doi') or '').strip(), flags=re.I).lower().rstrip('/.')
        if doi.startswith('10.') and doi not in found:
            found.append(doi)
        arxiv = re.sub(r'v\d+$', '', str(row.get('arxiv_id') or '').strip().lower().replace('arxiv:', ''))
        if arxiv and arxiv not in found:
            found.append(arxiv)
    return found


_PRINTED_ID = re.compile(r'10\.\d{4,9}/[^\s"<>]+|(?<=arxiv:)\s?\d{4}\.\d{4,5}', re.I)
_FRONT_HEADING = re.compile(r'^\W*(?:\d{1,2}\.?\s+)?(?:abstract|summary|introduction|background|references)\b', re.I | re.M)
#: A word right before an identifier or a title that makes it part of a sentence about another work.
_PROSE = frozenset('a an the of on in to for from by with and or that this these see as at our we is are was were be been using used '
                   'extend extends extending reported report reports corrects correct to about regarding cf'.split())
_NOTICE = re.compile(r'^\W*(?:(?:author|publisher)\W?s?\s+)?(?:erratum|errata|corrigend(?:um|a)|corrections?|addendum|expression\s+of\s+concern|'
                     r'retraction(?:\s+(?:note|notice|of)|\s*:|\W*$)|re\s*:|(?:comments?|commentary)\s+(?:on|to)\b|'
                     r'(?:(?:authors?|a)\W*s?\W*)?(?:reply|response|rebuttal)\b(?:\s+(?:to|from|by)\b|\W*$|\s*:)|letter\s*:)', re.I)
_NOTICE_AFTER = re.compile(r'^\W*(?:(?:an?|the|authors?)\W*s?\s+)?(?:erratum|corrigendum|correction|reply|response|comment|commentary|rebuttal)\b', re.I)
_ROMAN = re.compile(r'^(?:i{1,3}|iv|vi{0,3}|ix|x)$')
FRONT_CHARS = 2500


def _plain_id(value: str) -> str:
    """An identifier without its version suffix; arXiv DOIs as arXiv ids."""
    value = re.sub(r'(?:\.pdf|\.full)$', '', re.sub(r'\s+', '', value).lower().rstrip('.,;:)]}'))
    value = re.sub(r'^10\.48550/arxiv\.', '', value)
    return re.sub(r'(?:/?v\d+)$', '', value)


def _own_identifiers(front: str) -> List[str]:
    """Identifiers the document prints about itself: the first DOI and the first arXiv id not inside running text."""
    own: Dict[bool, str] = {}
    for match in _PRINTED_ID.finditer(front):
        line = re.split(r'\n|(?<=[.;])\s', front[max(0, match.start() - 160):match.start()])[-1]
        words = re.findall(r'[a-z]+', re.sub(r'https?://\S*$|(?:doi|arxiv)\W*$', '', line, flags=re.I).lower())
        if words and (words[-1] in _PROSE or words[-1] == 'article' or len(words) > 12):
            continue
        rest = re.findall(r'[a-z]+', front[match.end():match.end() + 40].split('\n')[0].lower())
        if rest and rest[0] in _PROSE:
            continue
        own.setdefault(match.group(0).startswith('10.'), _plain_id(match.group(0)))
    return list(own.values())


def _is_notice(front: str, cited_title: str) -> bool:
    """The document is an erratum, a comment or a reply, and the cited work is not."""
    if _NOTICE.match(cited_title or ''):
        return False
    lines = [line.strip() for line in front[:1200].split('\n') if line.strip()]
    return any(_NOTICE.match(line) for line in lines[:12])


#: What may stand between a title and the text: journal, dates, identifiers, places, headings.
_AFTER_TITLE = re.compile(
    r'(?:doi|https?|www|arxiv|issn|pmid|received|accepted|published|submitted|revised|available\s+online|correspond\w*|copyright|cite\s+this|'
    r'j|journal\s+of|keywords?|abstract|summary|introduction|background|(?:department|dept|institute|university|faculty|school|division)\b\.?\s+(?:of|for))\b', re.I)
#: The same on a line of its own; inside a line these can be words of a longer title.
_NEXT_LINE = re.compile(r'(?:journal|vol|volume|issue|page|open|original|research|article|review|preprint|version|citation|department|dept|institute|'
                        r'university|faculty|school|division|hospital|cent(?:er|re))\b[^\n]{0,60}(?:\n|$)', re.I)
#: "Title | A randomised trial": the kind of study as a subtitle. Other words in it may name another study ("A Diabetes Trial").
_KIND = r'(?:trials?|study|studies|reviews?|meta-?\s?analys[ie]s|analysis|cohort|survey|experiments?|report)\b'
_DESIGN = (r'(?:(?:randomi[sz]ed|(?:placebo-|un)?controlled|clinical|(?:single|double|triple|open|observer|assessor)[- ](?:blind(?:ed)?|masked|label)|'
           r'(?:multi|single|two)-?\s?cent(?:er|re)|multinational|international|national|nationwide|population-based|registry-based|hospital-based|'
           r'prospective|retrospective|observational|cross-?sectional|longitudinal|cohort|case-control|case|parallel-group|cross-?over|cluster|factorial|'
           r'pragmatic|adaptive|pilot|feasibility|exploratory|experimental|comparative|qualitative|quantitative|mixed-methods?|simulation|'
           r'modell?ing|systematic|scoping|narrative|literature|critical|umbrella|rapid|network|non-?inferiority|equivalence|superiority|'
           r'phase\s+(?:\d[ab]?|i{1,3}|iv))[\s,]+)')
_SUBTITLE = re.compile(r'(?:an?\s+|the\s+)?%s{0,8}%s(?:\s+(?:and|with|of)\s+(?:an?\s+)?%s{0,8}%s)*' % (_DESIGN, _KIND, _DESIGN, _KIND), re.I)
#: "Title - Example Journal", as in the heading of a web page.
_SITE = re.compile(r'(?:[\w&.]+[ \t]+){0,6}journal[ \t]*(?:\||\n|$)', re.I)
#: Papers that carry the title of another one.
_COMPANION = re.compile(r'\b(?:protocol|rationale\s+and\s+design|design\s+and\s+rationale|statistical\s+analysis\s+plan|follow-?\s?up|secondary\s+analysis|'
                        r'sub-?study|sub-?group|post\W?hoc|interim|cost\W?effectiveness|cost\s+analysis|part\s+(?:\d|[ivx]+\b|one|two|three|four)|update|supplement\w*)\b', re.I)
#: Words that carry a title on. A name does not begin with one.
_CARRY_ON = frozenset('a an the and or of in on to for from with without by at as versus vs via per among amongst between during after before under '
                      'over through using undergoing receiving following part phase ii iii iv vi vii viii ix aged who that which is are not'.split())
#: Printed before the names of the authors.
_AUTHOR_LABEL = re.compile(r'^(?:\W*(?:author\s+links\s+open\s+overlay\s+panel|author\(s\)|authors?|by|dr|prof(?:essor)?)(?![^\W_])[\s.:]*)+', re.I)
_LABELS = frozenset('title article original research paper report review open access study preprint short communication brief full text'.split())


@dataclass
class _Authors:
    """Names of the cited authors, folded, to recognise an author line."""
    surnames: Collection[str] = ()
    names: Collection[str] = ()

    @classmethod
    def of(cls, reference: Dict[str, Any]) -> '_Authors':
        authors = cited_fields(reference).get('authors') or []
        authors = [authors] if isinstance(authors, str) else authors
        text = ' '.join(str(author.get('name') or '') if isinstance(author, dict) else str(author) for author in authors)
        return cls(set(_surnames(reference)), set(fold(text).split()))

    def begin(self, text: str) -> bool:
        """*text* starts with a cited author. "Treated Early | Jane Roe" does not."""
        text = _AUTHOR_LABEL.sub('', text)
        words = [(match.start(), fold(match.group(0))) for match in re.finditer(r'[^\W\d_]+', text[:120])][:8]
        surname = next((position for position, word in words if word in self.surnames), None)
        if not words or surname is None:
            return False
        first = words[0][1]
        given = first in self.names or len(first) == 1 or first[0] in {name for name in self.names if len(name) == 1}
        if first == 'a' and len(words) > 1 and not (words[1][1] in self.names or len(words[1][1]) == 1):
            given = False                          # "A randomised study | Jane Roe" is not "A Roe"
        # Another author may be printed first: "Ann Poe, Jane Roe".
        listed = ',' in text[:surname] and '\n' not in text[:surname]
        return (given or listed) and not any(word in _CARRY_ON and len(word) > 1 for _position, word in words if _position < surname
                                             and word not in self.names)


def _title_ends(rest: str, authors: _Authors, exactly: bool) -> bool:
    """Whether the title is over where *rest* begins, or runs on and names another work.

    Letter case and line breaks say nothing: "in Adults | With Diabetes" is a
    longer title. Unless what follows is known to end a title, the answer is
    no. A subtitle or a bracket may only give the kind of study, and the title
    has to end after it. *exactly*: a subtitle is not accepted either.
    """
    rest = re.sub(r'^(?:[ \t]*(?:[*\u2020\u2021\u00a7\u00b6#\u00b9\u00b2\u00b3\u2070-\u2079]+|(?<!\s)\d(?!\d)))+', '', rest)
    if not rest.strip():
        return True
    if _NOTICE_AFTER.match(rest):
        return False
    subtitle = re.match(r'\s*[:\u2013\u2014-]+\s*', rest)
    bracket = re.match(r'[\s.,;|]*[(\[]\s*([^()\[\]]*)[)\]]?', rest)
    new_paragraph = bool(re.match(r'[^\S\n]*\n\s*\n', rest))
    line = re.split(r'\n\s*\n', rest.strip())[0][:200]

    def ends_after(kind: Optional['re.Match[str]'], text: str) -> bool:
        return bool(kind) and not exactly and not _COMPANION.search(line) and _title_ends(text[kind.end():], authors, exactly)

    if subtitle:
        text = rest[subtitle.end():]
        if authors.begin(text) or not exactly and _SITE.match(text):
            return True
        return ends_after(_SUBTITLE.match(text), text)
    if bracket:
        inside = bracket.group(1).strip()
        if re.fullmatch(r'\d{4}', inside) or _AFTER_TITLE.match(inside) or inside and set(fold(inside).split()) <= _LABELS:
            return _title_ends(rest[bracket.end():], authors, exactly)
        return bool(_SUBTITLE.fullmatch(inside)) and ends_after(bracket, rest)
    text = re.sub(r'^[\s.,;|?!]+', '', rest)
    if not text or not re.match(r'[^\W_]', text) or re.match(r'\d{4}\b|\d+\s*[;:(]|10\.\d{4}', text):
        return True                                # a date, a volume, an identifier or a symbol
    if re.match(r'\d', text):
        return False                               # "... in adults 2"
    own_line = '\n' in rest[:len(rest) - len(text)]
    if authors.begin(text) or _AFTER_TITLE.match(text) or own_line and _NEXT_LINE.match(text):
        return True
    kind = _SUBTITLE.match(text)
    if kind and (own_line or re.match(r'an?\s', text, re.I)):
        return ends_after(kind, text)
    first = fold(re.match(r'[^\W_]+', text).group(0))
    if new_paragraph:
        # Running text without a heading, or the rest of a title set apart ("With Diabetes").
        if first in _CARRY_ON and re.match(r'\w+\W+[A-Z]', text):
            return False
        return len(line) >= 120 or (not authors.surnames and first not in _CARRY_ON)
    # Names of people, when the reference does not say who wrote the work.
    names = re.findall(r'[^\W\d_]+', text.split('\n')[0])
    return not authors.surnames and len(names) >= 2 and all(name[0].isupper() for name in names) \
        and not any(fold(name) in _CARRY_ON and len(name) > 1 for name in names)


def _title_begins(before: str) -> bool:
    """Nothing in front of the title makes it part of a sentence or of a longer title."""
    line = re.split(r'\n\s*\n|(?<=[.;!?])\s', before)[-1]
    words = re.findall(r'[^\W\d_]+', line.lower())
    if words and words[-1] in _PROSE or re.search(r'["\u201c\u2018\u00ab]\s*$', before):
        return False
    label = re.search(r'([^\n]*)[:\u2013\u2014-]\s*$', line)      # "Cost analysis: Synthetic trial ..."
    return not label or all(word in _LABELS for word in re.findall(r'[^\W\d_]+', label.group(1).lower()))


def _find_title(title: str, front: str, authors: _Authors = _Authors(), exactly: bool = False) -> Optional[str]:
    """``exact`` or ``words`` when *title* stands where a title stands, else None."""
    wanted = fold(title)
    compact = wanted.replace(' ', '')
    words = [word for word in dict.fromkeys(wanted.split()) if len(word) > 2 or word.isdigit() or _ROMAN.match(word)]
    if not compact:
        return None
    if len(compact) < 12:
        # A one-word title proves something only as a line of its own.
        return 'exact' if any(fold(line) == wanted for line in front.split('\n')) else None

    def stands_alone(start: int, end: int) -> bool:
        return _title_begins(front[max(0, start - 200):start]) and _title_ends(front[end:end + 400], authors, exactly)

    # Offsets of the comparison form back to the text.
    plain, offsets = [], []
    for position, char in enumerate(front):
        for piece in fold(char).replace(' ', ''):
            plain.append(piece)
            offsets.append(position)
    joined = ''.join(plain)
    position = joined.find(compact)
    while position >= 0:
        if stands_alone(offsets[position], offsets[position + len(compact) - 1] + 1):
            return 'exact'
        position = joined.find(compact, position + 1)
    if len(words) < 3:
        return None
    # The same words with other punctuation, order or small words. One missing word is another title.
    found = [(match.start(), match.end(), fold(match.group(0))) for match in re.finditer(r'\w+', front)]
    needed = Counter(word for word in wanted.split() if word in words)
    size = len(wanted.split()) + 2
    for index in range(len(found)):
        if found[index][2] not in words:
            continue
        part = found[index:index + size]
        missing = Counter(needed)
        for _start, end, word in part:
            missing[word] -= 1
            if all(missing[name] <= 0 for name in needed):
                if stands_alone(part[0][0], end):
                    return 'words'
                break
    return None


def check_identity(reference: Dict[str, Any], text: str) -> Tuple[bool, str, List[str]]:
    """``(matches, how, flags)`` for the opening of *text* against the cited work.

    The document has to say what it is: its own identifier, or the title where
    a title stands. A mention of the cited work in running text, an erratum, a
    comment, and a title that differs by a word or runs on are other works.
    """
    title = str(cited_fields(reference).get('title') or reference.get('title') or '')
    heading = next((match for match in _FRONT_HEADING.finditer(text[:6000]) if match.start() > 40), None)
    front = text[:min(FRONT_CHARS, heading.start())] if heading else text[:FRONT_CHARS]
    identifiers = {_plain_id(value) for value in _identifiers(reference)}
    # A DOI in the first page's footer follows the abstract; the reference list comes later still.
    listed = re.search(r'^\W*references\b', text[:6000], re.I | re.M)
    own = _own_identifiers(text[:min(6000, listed.start() if listed and listed.start() > 40 else 6000)])
    if _is_notice(front, title):
        return False, 'mismatch', []
    if identifiers & set(own):
        return True, 'identifier', []
    same_kind = {value.startswith('10.') for value in identifiers} & {value.startswith('10.') for value in own}
    flags = ['different_version'] if same_kind else []
    how = _find_title(title, front, _Authors.of(reference), exactly=bool(flags))
    if how == 'exact' or (how and not flags):
        return True, 'title', flags
    return False, 'mismatch', flags


_ENGLISH = frozenset('the of and in to with for was were that is by from this'.split())


def _looks_non_english(text: str) -> bool:
    words = re.findall(r'[^\W\d_]+', text[:8000].lower())
    return len(words) > 150 and sum(1 for word in words if word in _ENGLISH) / len(words) < 0.08


# ---------------------------------------------------------------------------
# Reading
# ---------------------------------------------------------------------------

def _finish(source: Source, reference: Dict[str, Any], document: Document) -> Source:
    source.document = document
    source.sha256 = document.sha256
    source.chars = len(document.text)
    source.pages = document.pages
    if source.truncated:
        source.flags.append('truncated_source')
    if _looks_non_english(document.text):
        source.flags.append('language_mismatch')
    return source


def source_from_upload(reference: Dict[str, Any], data: bytes, *, confirmed: bool = False,
                       retrieved_at: Optional[str] = None) -> Source:
    """Read a PDF the user supplied for *reference*. Raises :class:`UploadError`."""
    if len(data) > MAX_UPLOAD_BYTES or not data[:1024].lstrip().startswith(b'%PDF-'):
        raise UploadError(f'Choose a PDF under {MAX_UPLOAD_BYTES // (1024 * 1024)} MB.')
    if not _READERS.acquire(timeout=_READER_WAIT):
        raise UploadError('Other files are being read. Try again in a minute.')
    try:
        document = document_from_pdf(data)       # refuses a file with too many pages before it reads any
    except TooManyPages as exc:
        raise UploadError(f'{exc} Choose a PDF with at most {MAX_UPLOAD_PAGES} pages.') from exc
    except PdfReaderMissing as exc:
        raise UploadError(str(exc)) from exc
    except ValueError as exc:
        raise UploadError('The PDF could not be read. It may be damaged or password protected.') from exc
    finally:
        _READERS.release()
    readable = len(document.text.strip())
    if 80 <= readable < MIN_FULLTEXT_CHARS:
        raise UploadError(f'Only {readable} characters of text could be read from this PDF, too little for a full text '
                          f'(at least {MIN_FULLTEXT_CHARS}). Choose the complete paper with a text layer.')
    if readable < MIN_FULLTEXT_CHARS:
        raise UploadError('No text could be read from this PDF. It may be a scan.')
    source = Source(basis=BASIS_UPLOAD, origin='upload', retrieved_at=retrieved_at or utc_now())
    matches, how, flags = check_identity(reference, document.text)
    source.flags.extend(flags)
    if matches:
        source.identity = how
    elif confirmed:
        source.identity = 'confirmed_by_user'
        source.flags.append('identity_confirmed_by_user')
    else:
        source.identity = 'mismatch'
        source.reason = R_SOURCE_IDENTITY
    return _finish(source, reference, document)


#: The reading of the file and the check that it is the cited work; an upload kept by another version is read again.
_READER = f'{SEGMENT_VERSION}/{RULES_VERSION}'


def upload_record(source: Source) -> Dict[str, Any]:
    """What to keep of an accepted upload, so that the PDF is not read again for every run."""
    assert source.document is not None
    return {'reader': _READER, 'text': source.document.text, 'pages': source.pages, 'sections': source.document.sections,
            'identity': source.identity, 'flags': source.flags, 'retrieved_at': source.retrieved_at}


def source_from_record(record: Any) -> Optional[Source]:
    """The source kept by :func:`upload_record`, or None when it was made by another version of the reader."""
    if not isinstance(record, dict) or record.get('reader') != _READER or not record.get('text'):
        return None
    document = Document(text=record['text'], kind='pdf', pages=record.get('pages'),
                        sections=[(int(start), str(name)) for start, name in record.get('sections') or []])
    return Source(basis=BASIS_UPLOAD, origin='upload', document=document, sha256=document.sha256, chars=len(document.text),
                  pages=document.pages, retrieved_at=record.get('retrieved_at'), identity=record.get('identity'),
                  flags=list(record.get('flags') or []))


def _fetch_record(reference: Dict[str, Any]) -> Dict[str, Any]:
    """Text and provenance from the shared retrieval module.

    ``get_reference_fulltext_record`` (text, label, url, version, truncated,
    reason) is used when the module offers it; the two-value function is the
    contract every version has.
    """
    from refchecker.utils import reference_fulltext as module

    detailed = getattr(module, 'get_reference_fulltext_record', None)
    if callable(detailed):
        record = detailed(reference)
        if isinstance(record, dict):
            return record
    text, label = module.get_reference_fulltext(reference)
    cap = getattr(module, '_MAX_FULLTEXT_CHARS', None)
    return {'text': text, 'label': label, 'truncated': bool(text and cap and len(text) >= cap)}


def _stored_abstract(reference: Dict[str, Any]) -> str:
    enrichment = reference.get('enrichment')
    abstract = enrichment.get('abstract') if isinstance(enrichment, dict) else None
    # The machine-written summary (``tldr``) is never read as source text.
    return abstract.strip() if isinstance(abstract, str) else ''


def fetch_source(reference: Dict[str, Any], fetch: Optional[Callable[[Dict[str, Any]], Dict[str, Any]]] = None) -> Source:
    """Open-access full text, else the stored abstract, else a reason."""
    record: Dict[str, Any] = {}
    try:
        record = (fetch or _fetch_record)(reference) or {}
    except Exception as exc:  # noqa: BLE001 - a failed source is a reported outcome
        logger.info('citation check: full text lookup failed (%s)', type(exc).__name__)
        record = {'text': None, 'reason': 'unavailable'}
    text, label = record.get('text'), str(record.get('label') or '').lower()
    reason = _FAILURES.get(str(record.get('reason') or '').lower(), R_NO_SOURCE_TEXT)
    mismatch = False
    if isinstance(text, str) and text.strip() and label != 'tldr':
        basis = BASIS_ABSTRACT if label == 'abstract' else (BASIS_TRUNCATED if record.get('truncated') else BASIS_FULL)
        source = Source(basis=basis, origin=label or None, url=record.get('url'), version=record.get('version'),
                        truncated=bool(record.get('truncated')), retrieved_at=record.get('retrieved_at') or utc_now())
        document = document_from_text(text)
        if basis == BASIS_ABSTRACT:
            source.identity = 'not_applicable'
            return _finish(source, reference, document)
        if len(document.text) < 400:
            reason = R_SOURCE_TOO_SHORT
        else:
            matches, how, flags = check_identity(reference, text)
            source.identity = how
            source.flags.extend(flags)
            if matches:
                return _finish(source, reference, document)
            mismatch = True
    abstract = _stored_abstract(reference)
    if len(abstract) >= MIN_ABSTRACT_CHARS:
        # The stored abstract belongs to the record the reference was matched to.
        source = Source(basis=BASIS_ABSTRACT, origin='matched record', identity='not_applicable', retrieved_at=None,
                        truncated=len(abstract) >= STORED_ABSTRACT_CAP)
        return _finish(source, reference, document_from_text(abstract))
    return Source(basis=None, reason=R_SOURCE_IDENTITY if mismatch else reason,
                  identity='mismatch' if mismatch else None)


def upload_sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


__all__ = ['Source', 'UploadError', 'check_identity', 'content_words', 'fetch_source', 'source_from_record', 'source_from_upload',
           'upload_record', 'upload_sha', 'utc_now']
