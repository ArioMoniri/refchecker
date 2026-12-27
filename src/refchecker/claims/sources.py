"""The text of a cited work: where it came from, how complete it is, and
whether it is the cited work at all.

Retrieval itself is ``refchecker.utils.reference_fulltext`` (open access only).
"""

from __future__ import annotations

import hashlib
import logging
import re
import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple

from .document import Document, document_from_pdf, document_from_text
from .labels import (BASIS_ABSTRACT, BASIS_FULL, BASIS_TRUNCATED, BASIS_UPLOAD, R_NO_SOURCE_TEXT,
                     R_SOURCE_IDENTITY, R_SOURCE_PAYWALLED, R_SOURCE_REFUSED, R_SOURCE_TOO_SHORT,
                     R_SOURCE_UNAVAILABLE, R_SOURCE_UNREADABLE)
from .markers import cited_fields, fold
from .passages import PassageIndex, content_words

logger = logging.getLogger(__name__)

MAX_UPLOAD_BYTES = 50 * 1024 * 1024
MAX_UPLOAD_PAGES = 500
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


def check_identity(reference: Dict[str, Any], text: str) -> Tuple[bool, str, List[str]]:
    """``(matches, how, flags)`` for the opening of *text* against the cited work."""
    opening = text[:6000]
    compact = re.sub(r'\s+', '', opening.lower())
    identifiers = _identifiers(reference)
    flags: List[str] = []
    printed = [doi.rstrip('.,;)').lower() for doi in re.findall(r'10\.\d{4,9}/[^\s"<>]+', opening[:3000], re.I)]
    cited_dois = [value for value in identifiers if value.startswith('10.')]
    if printed and cited_dois and not any(p.startswith(c) or c.startswith(p) for p in printed for c in cited_dois):
        flags.append('different_version')
    if any(value.replace(' ', '') in compact for value in identifiers):
        return True, 'identifier', [flag for flag in flags if flag != 'different_version']
    title = fold(cited_fields(reference).get('title') or reference.get('title'))
    if title.replace(' ', '') and len(title) >= 12 and title.replace(' ', '') in fold(text[:4000]).replace(' ', ''):
        return True, 'title', flags
    words = [word for word in dict.fromkeys(title.split()) if len(word) > 2]
    if len(words) >= 3:
        head = fold(text[:4000])
        window = max(80, 2 * len(title))
        for start in range(0, max(1, len(head) - window // 2), max(20, window // 4)):
            part = set(head[start:start + window].split())
            if sum(1 for word in words if word in part) >= 0.8 * len(words):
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
    try:
        document = document_from_pdf(data)
    except ValueError as exc:
        raise UploadError('The PDF could not be read. It may be damaged or password protected.') from exc
    if (document.pages or 0) > MAX_UPLOAD_PAGES:
        raise UploadError(f'Choose a PDF with at most {MAX_UPLOAD_PAGES} pages.')
    if len(document.text) < MIN_FULLTEXT_CHARS:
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


__all__ = ['Source', 'UploadError', 'check_identity', 'content_words', 'fetch_source', 'source_from_upload', 'upload_sha', 'utc_now']
