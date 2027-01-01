"""Corpus inputs for research-scale runs.

This module turns a heterogeneous list of paper identifiers (arXiv ids, DOIs,
PMIDs, PMCIDs, OpenAlex ids, URLs, files, directories, globs) into paper specs
the bulk pipeline can process, and fetches *structured* reference lists where
a publisher or repository provides one.

Structured sources are preferred over PDF text because PDF extraction is the
largest known source of false "fabricated reference" flags in corpus audits.
Every paper records the ``extraction_method`` that produced its references so
downstream analyses can stratify by it.

Extraction methods produced here:

``pmc_jats``
    Reference list parsed from the PubMed Central JATS XML of the article.
    Contains every reference the publisher deposited, matched or not.
``crossref_deposited``
    References the publisher deposited with Crossref. Contains unmatched
    references too (as unstructured strings), but coverage depends on the
    publisher.
``pubmed_reference_list``
    The reference list in the article's PubMed record (opt-in). It holds the
    citation text of each reference with the ids NLM matched to it, also for
    articles whose full text PMC does not give out. PubMed has no list for
    many articles, and a list may be partial.
``openalex_referenced_works``
    OpenAlex's resolved outgoing citations. **Only references OpenAlex could
    match to a real work are present**, so a fabricated reference can never
    appear in this list. It is therefore opt-in and unsuitable for estimating
    fabrication rates; it is offered for metadata-accuracy audits only.
"""

from __future__ import annotations

import csv
import glob as _glob
import hashlib
import io
import logging
import os
import random
import re
import threading
import time
import xml.etree.ElementTree as ET
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

from refchecker.utils.text_files import read_text_file

logger = logging.getLogger(__name__)

SUPPORTED_FILE_EXTENSIONS = ('.pdf', '.tex', '.txt', '.bib', '.bbl')

SPEC_ARXIV = 'arxiv'
SPEC_DOI = 'doi'
SPEC_PMID = 'pmid'
SPEC_PMCID = 'pmcid'
SPEC_OPENALEX = 'openalex'
SPEC_FILE = 'file'
SPEC_DIRECTORY = 'directory'
SPEC_GLOB = 'glob'
SPEC_URL = 'url'
SPEC_UNKNOWN = 'unknown'

STRUCTURED_SPEC_TYPES = frozenset({SPEC_DOI, SPEC_PMID, SPEC_PMCID, SPEC_OPENALEX})

METHOD_PMC_JATS = 'pmc_jats'
METHOD_CROSSREF = 'crossref_deposited'
METHOD_PUBMED = 'pubmed_reference_list'
METHOD_OPENALEX = 'openalex_referenced_works'
DEFAULT_STRUCTURED_SOURCES = (METHOD_PMC_JATS, METHOD_CROSSREF)
ALL_STRUCTURED_SOURCES = (METHOD_PMC_JATS, METHOD_CROSSREF, METHOD_PUBMED, METHOD_OPENALEX)
#: Lists deposited as such, where one entry can mix two references (nothing
#: was deposited when a PDF was parsed; OpenAlex lists only resolved works).
DEPOSITED_METHODS = frozenset({METHOD_PMC_JATS, METHOD_CROSSREF, METHOD_PUBMED})
_SOURCE_ALIASES = {
    'jats': METHOD_PMC_JATS, 'pmc': METHOD_PMC_JATS, METHOD_PMC_JATS: METHOD_PMC_JATS,
    'crossref': METHOD_CROSSREF, METHOD_CROSSREF: METHOD_CROSSREF,
    'pubmed': METHOD_PUBMED, METHOD_PUBMED: METHOD_PUBMED,
    'openalex': METHOD_OPENALEX, METHOD_OPENALEX: METHOD_OPENALEX,
}

_DOI_RE = re.compile(r'^10\.\d{4,9}/\S+$')
_ARXIV_DOI_RE = re.compile(r'^10\.48550/arxiv\.(.+)$', re.IGNORECASE)
_PMCID_RE = re.compile(r'^PMC\d+$', re.IGNORECASE)
_OPENALEX_RE = re.compile(r'^W\d{4,}$')
_NEW_ARXIV_RE = re.compile(r'^\d{4}\.\d{4,5}(v\d+)?$')
_OLD_ARXIV_RE = re.compile(r'^[a-z\-]+(\.[A-Z]{2})?/\d{7}(v\d+)?$')


# ---------------------------------------------------------------------------
# Spec detection and expansion
# ---------------------------------------------------------------------------

def parse_structured_sources(value: Optional[str]) -> Tuple[str, ...]:
    """Parse a ``--structured-sources`` value into canonical method names."""
    if value is None:
        return DEFAULT_STRUCTURED_SOURCES
    value = value.strip().lower()
    if value in ('', 'none', 'off'):
        return ()
    if value == 'all':
        return ALL_STRUCTURED_SOURCES
    sources: List[str] = []
    for part in value.split(','):
        part = part.strip()
        if not part:
            continue
        if part not in _SOURCE_ALIASES:
            raise ValueError(
                f"Unknown structured source '{part}'. Use a comma-separated list of: jats, crossref, pubmed, openalex"
            )
        canonical = _SOURCE_ALIASES[part]
        if canonical not in sources:
            sources.append(canonical)
    return tuple(sources)


def is_pdf_url(url: str) -> bool:
    """Whether a URL is taken to be the PDF of the paper rather than a web page about it."""
    lower = url.lower()
    return (lower.endswith('.pdf') or 'pdf' in lower or '/content' in url
            or 'bitstreams' in url or url.endswith('/download'))


def doi_from_url(url: str) -> str:
    """The DOI inside a publisher page's address (``.../doi/full/10.1002/x``), else ''."""
    match = re.search(r'10\.\d{4,9}/[^\s?#&;]+', url)
    if not match:
        return ''
    doi = re.sub(r'/(?:full|abstract|html|references|meta|summary)/?$', '', match.group(0), flags=re.IGNORECASE)
    return doi.rstrip('.,;)]}\'"/').lower()


def detect_spec_type(spec: str, allow_local: bool = True) -> Tuple[str, str]:
    """Classify one input line.

    Returns ``(spec_type, normalized_identifier)``. Explicit prefixes
    (``doi:``, ``pmid:``, ``pmcid:``, ``openalex:``, ``arxiv:``) always win; a
    bare integer is treated as a PMID only when it is 5-9 digits long and no
    file of that name exists.

    With ``allow_local=False`` the filesystem is never consulted: local files,
    directories and globs are not recognised (they come back as ``unknown``).
    Servers use this so a paper list cannot read files on the host.
    """
    raw = (spec or '').strip()
    if not raw:
        return SPEC_UNKNOWN, ''
    lower = raw.lower()

    for prefix, spec_type in (
        ('doi:', SPEC_DOI), ('pmid:', SPEC_PMID), ('pmcid:', SPEC_PMCID),
        ('pmc:', SPEC_PMCID), ('openalex:', SPEC_OPENALEX), ('arxiv:', SPEC_ARXIV),
    ):
        if lower.startswith(prefix):
            ident = raw[len(prefix):].strip()
            if spec_type == SPEC_PMCID and not ident.upper().startswith('PMC'):
                ident = 'PMC' + ident
            if spec_type == SPEC_PMCID:
                ident = ident.upper()
            if spec_type == SPEC_DOI:
                arxiv_match = _ARXIV_DOI_RE.match(ident)
                if arxiv_match:
                    return SPEC_ARXIV, arxiv_match.group(1)
                ident = ident.lower()
            if spec_type == SPEC_OPENALEX:
                ident = ident.rsplit('/', 1)[-1].upper()
            return spec_type, ident

    if lower.startswith('http://') or lower.startswith('https://'):
        doi_match = re.match(r'^https?://(?:dx\.)?doi\.org/(10\.\S+)$', raw, re.IGNORECASE)
        if doi_match:
            doi = doi_match.group(1)
            arxiv_match = _ARXIV_DOI_RE.match(doi)
            if arxiv_match:
                return SPEC_ARXIV, arxiv_match.group(1)
            return SPEC_DOI, doi.lower()
        pmc_match = re.search(r'ncbi\.nlm\.nih\.gov/(?:pmc/)?articles/(PMC\d+)', raw, re.IGNORECASE)
        if pmc_match:
            return SPEC_PMCID, pmc_match.group(1).upper()
        pmid_match = re.match(r'^https?://pubmed\.ncbi\.nlm\.nih\.gov/(\d+)/?', raw, re.IGNORECASE)
        if pmid_match:
            return SPEC_PMID, pmid_match.group(1)
        oa_match = re.match(r'^https?://(?:api\.)?openalex\.org/(?:works/)?(W\d+)', raw, re.IGNORECASE)
        if oa_match:
            return SPEC_OPENALEX, oa_match.group(1).upper()
        if 'arxiv.org/' in lower:
            return SPEC_ARXIV, raw
        if not is_pdf_url(raw):
            doi = doi_from_url(raw)
            if doi:
                return SPEC_DOI, doi
        return SPEC_URL, raw

    if allow_local:
        expanded = os.path.expanduser(raw)
        if os.path.isdir(expanded):
            return SPEC_DIRECTORY, expanded
        if os.path.isfile(expanded):
            return SPEC_FILE, expanded
        if any(ch in raw for ch in '*?[') and _glob.has_magic(expanded):
            return SPEC_GLOB, expanded

    if _PMCID_RE.match(raw):
        return SPEC_PMCID, raw.upper()
    if _DOI_RE.match(raw):
        arxiv_match = _ARXIV_DOI_RE.match(raw)
        if arxiv_match:
            return SPEC_ARXIV, arxiv_match.group(1)
        return SPEC_DOI, raw.lower()
    if _OPENALEX_RE.match(raw):
        return SPEC_OPENALEX, raw.upper()
    if _NEW_ARXIV_RE.match(raw) or _OLD_ARXIV_RE.match(raw):
        return SPEC_ARXIV, raw
    if raw.isdigit() and 5 <= len(raw) <= 9:
        return SPEC_PMID, raw
    return SPEC_UNKNOWN, raw


def canonical_spec(spec_type: str, identifier: str) -> str:
    """Return the canonical string stored in checkpoints and reports."""
    if spec_type == SPEC_DOI:
        return f'doi:{identifier}'
    if spec_type == SPEC_PMID:
        return f'pmid:{identifier}'
    if spec_type == SPEC_PMCID:
        return f'pmcid:{identifier}'
    if spec_type == SPEC_OPENALEX:
        return f'openalex:{identifier}'
    return identifier


def _list_directory(path: str, recursive: bool = True) -> List[str]:
    found: List[str] = []
    if recursive:
        for root, _dirs, files in os.walk(path):
            for name in files:
                if name.lower().endswith(SUPPORTED_FILE_EXTENSIONS):
                    found.append(os.path.join(root, name))
    else:
        for name in os.listdir(path):
            full = os.path.join(path, name)
            if os.path.isfile(full) and name.lower().endswith(SUPPORTED_FILE_EXTENSIONS):
                found.append(full)
    return sorted(found)


REMOTE_SPEC_TYPES = frozenset({SPEC_ARXIV, SPEC_URL}) | STRUCTURED_SPEC_TYPES


def unsupported_remote_specs(specs: Iterable[str]) -> List[str]:
    """Specs that are not a remote identifier (URL, arXiv, DOI, PMID, PMCID, OpenAlex).

    Used by servers, which accept only identifiers and never host paths.
    """
    bad: List[str] = []
    for spec in specs:
        spec_type, _ident = detect_spec_type(spec, allow_local=False)
        if spec_type not in REMOTE_SPEC_TYPES:
            bad.append(spec)
    return bad


def expand_input_specs(specs: Iterable[str], allow_local: bool = True) -> List[str]:
    """Expand directories and globs, canonicalise identifiers, keep order.

    Lines that cannot be classified are kept verbatim so the pipeline records
    them as a per-paper failure instead of silently dropping them.
    """
    expanded: List[str] = []
    seen: set = set()

    def _add(value: str) -> None:
        if value not in seen:
            seen.add(value)
            expanded.append(value)

    for spec in specs:
        spec_type, ident = detect_spec_type(spec, allow_local=allow_local)
        if spec_type == SPEC_DIRECTORY:
            for path in _list_directory(ident):
                _add(path)
        elif spec_type == SPEC_GLOB:
            for path in sorted(_glob.glob(ident, recursive=True)):
                if os.path.isdir(path):
                    for nested in _list_directory(path):
                        _add(nested)
                elif path.lower().endswith(SUPPORTED_FILE_EXTENSIONS):
                    _add(path)
        elif spec_type in STRUCTURED_SPEC_TYPES:
            _add(canonical_spec(spec_type, ident))
        elif spec_type == SPEC_ARXIV and not ident.lower().startswith('http'):
            _add(ident)
        else:
            _add(spec.strip())
    return expanded


# ---------------------------------------------------------------------------
# Paper list files (plain text or CSV) and sampling
# ---------------------------------------------------------------------------

_ID_COLUMNS = ('id', 'paper', 'paper_id', 'spec', 'identifier', 'doi', 'pmcid', 'pmid', 'arxiv_id', 'arxiv', 'openalex_id', 'url', 'path', 'file')


@dataclass
class CorpusEntry:
    spec: str
    metadata: Dict[str, str] = field(default_factory=dict)


def load_corpus_entries(list_path: str) -> List[CorpusEntry]:
    """Load a paper list.

    Plain text: one identifier per line, ``#`` comments and blanks ignored.
    CSV/TSV (by extension): the identifier is taken from the first column
    named one of ``id, paper, paper_id, spec, identifier, doi, pmcid, pmid,
    arxiv_id, arxiv, openalex_id, url, path, file``; all other columns (e.g.
    ``venue``, ``year``) are kept as per-paper metadata for stratified
    sampling and per-stratum summaries. With a ``citation`` column the file
    also holds the reference lists (see ``refchecker.core.reference_lists``).
    """
    lower = list_path.lower()
    entries: List[CorpusEntry] = []
    if lower.endswith('.csv') or lower.endswith('.tsv'):
        delimiter = '\t' if lower.endswith('.tsv') else ','
        from refchecker.core.reference_lists import read_reference_lists
        lists = read_reference_lists(list_path)
        if lists:  # one row per citation: each citing article is one entry
            return [CorpusEntry(spec=supplied.spec, metadata=dict(supplied.metadata)) for supplied in lists]
        with io.StringIO(read_text_file(list_path)) as handle:
            reader = csv.DictReader(handle, delimiter=delimiter)
            fieldnames = [name for name in (reader.fieldnames or []) if name]
            lowered = {name.strip().lower(): name for name in fieldnames}
            id_column = next((lowered[name] for name in _ID_COLUMNS if name in lowered), None)
            if id_column is None:
                raise ValueError(
                    f"{list_path}: no identifier column found. Expected one of: {', '.join(_ID_COLUMNS)}"
                )
            for row in reader:
                spec = (row.get(id_column) or '').strip()
                if not spec or spec.startswith('#'):
                    continue
                if id_column.strip().lower() in ('doi', 'pmid', 'pmcid', 'openalex_id') and ':' not in spec.split('/')[0]:
                    prefix = id_column.strip().lower().replace('_id', '')
                    if not spec.lower().startswith('http'):
                        spec = f'{prefix}:{spec}'
                metadata = {
                    key.strip().lower(): (value or '').strip()
                    for key, value in row.items()
                    if key and key != id_column
                }
                entries.append(CorpusEntry(spec=spec, metadata=metadata))
    else:
        for line in read_text_file(list_path).splitlines():
            spec = line.strip()
            if spec and not spec.startswith('#'):
                entries.append(CorpusEntry(spec=spec))
    if not entries:
        raise ValueError(f"No paper specifications found in {list_path}")
    return entries


def sample_entries(
    entries: Sequence[CorpusEntry],
    n: int,
    seed: int = 0,
    stratify_by: Optional[str] = None,
) -> List[CorpusEntry]:
    """Draw a reproducible random sample of *n* entries.

    With *stratify_by* (a metadata column), the sample is allocated
    proportionally across strata using largest-remainder rounding, with at
    least one paper per non-empty stratum when *n* allows. The original list
    order is preserved in the output so runs are comparable.
    """
    if n <= 0:
        raise ValueError('--sample must be a positive integer')
    total = len(entries)
    if n >= total:
        return list(entries)
    rng = random.Random(seed)
    indices = list(range(total))

    if not stratify_by:
        chosen = set(rng.sample(indices, n))
        return [entries[i] for i in indices if i in chosen]

    key = stratify_by.strip().lower()
    strata: Dict[str, List[int]] = defaultdict(list)
    for index, entry in enumerate(entries):
        strata[entry.metadata.get(key, '')].append(index)
    if len(strata) == 1 and '' in strata:
        raise ValueError(f"--sample-stratify-by '{stratify_by}': no such column in the paper list")

    names = sorted(strata)
    quotas = {name: n * len(strata[name]) / total for name in names}
    alloc = {name: int(quotas[name]) for name in names}
    if n >= len(names):
        for name in names:
            if alloc[name] == 0:
                alloc[name] = 1
    remaining = n - sum(alloc.values())
    if remaining > 0:
        order = sorted(names, key=lambda name: (-(quotas[name] - int(quotas[name])), name))
        cursor = 0
        while remaining > 0 and cursor < 10 * len(order):
            name = order[cursor % len(order)]
            if alloc[name] < len(strata[name]):
                alloc[name] += 1
                remaining -= 1
            cursor += 1
    elif remaining < 0:
        order = sorted(names, key=lambda name: (-alloc[name], name))
        cursor = 0
        while remaining < 0 and cursor < 10 * len(order):
            name = order[cursor % len(order)]
            if alloc[name] > 1:
                alloc[name] -= 1
                remaining += 1
            cursor += 1

    chosen: set = set()
    for name in names:
        take = min(alloc[name], len(strata[name]))
        chosen.update(rng.sample(strata[name], take))
    return [entries[i] for i in indices if i in chosen]


def hash_specs(specs: Sequence[str]) -> str:
    """Stable SHA-256 of the ordered input list (for the run manifest)."""
    digest = hashlib.sha256()
    for spec in specs:
        digest.update(spec.encode('utf-8', errors='replace'))
        digest.update(b'\n')
    return digest.hexdigest()


# ---------------------------------------------------------------------------
# HTTP access with per-host politeness
# ---------------------------------------------------------------------------

class SourceUnavailable(Exception):
    """A structured source could not be reached (rate limit, outage).

    ``rate_limited`` is True when every failed attempt was an HTTP 429, so
    throttling can be reported apart from an outage.
    """

    def __init__(self, message: str = '', rate_limited: bool = False) -> None:
        super().__init__(message)
        self.rate_limited = rate_limited


class NoReferencesExpected(LookupError):
    """No source has a reference list, and the item's metadata says it is a
    kind that normally has none (an erratum, a one-page abstract, ...)."""


#: Crossref and OpenAlex work types that normally carry no reference list.
NO_REFERENCE_WORK_TYPES = frozenset({
    'erratum', 'paratext', 'retraction', 'supplementary-materials', 'peer-review', 'component',
})


# The per-host spacing lives in refchecker.utils.http_throttle so the PubMed
# and Semantic Scholar checkers share the same instance (one budget per host).
from refchecker.utils.http_throttle import HOST_THROTTLE as _THROTTLE, HostThrottle as _HostThrottle  # noqa: E402
from refchecker.utils.http_throttle import parse_retry_after as _parse_retry_after, retry_delay as _retry_delay  # noqa: E402
from refchecker.utils.http_throttle import CROSSREF_HOST, crossref_slot  # noqa: E402

#: Attempts per structured-source request (REFCHECKER_SOURCE_MAX_ATTEMPTS).
#: With jittered exponential back-off from 2 s, capped at 60 s per wait, six
#: attempts ride out roughly a minute of 429s, 5xx or timeouts before a paper
#: is reported as source_unavailable.
DEFAULT_SOURCE_MAX_ATTEMPTS = 6
SOURCE_RETRY_BASE = 2.0
SOURCE_RETRY_CAP = 60.0
#: A longer ``Retry-After`` is not waited for here: a bulk run asks again at its end.
RETRY_AFTER_CAP = 300.0
# Overridable in tests (no real sleeps).
_sleep = time.sleep


def _source_max_attempts() -> int:
    try:
        value = int(os.getenv('REFCHECKER_SOURCE_MAX_ATTEMPTS') or DEFAULT_SOURCE_MAX_ATTEMPTS)
    except ValueError:
        value = DEFAULT_SOURCE_MAX_ATTEMPTS
    return max(1, value)
_HOST_INTERVALS = {
    'eutils.ncbi.nlm.nih.gov': 0.34,   # 3 req/s without an API key
    'pmc.ncbi.nlm.nih.gov': 0.34,
    'api.crossref.org': 0.2,
    'api.openalex.org': 0.11,
}
_CALL_COUNTS: Dict[str, Dict[str, int]] = defaultdict(lambda: {'ok': 0, 'failed': 0})
_CALL_LOCK = threading.Lock()


def corpus_api_call_counts() -> Dict[str, Dict[str, int]]:
    """Snapshot of structured-source request counts (for the manifest)."""
    with _CALL_LOCK:
        return {host: dict(counts) for host, counts in _CALL_COUNTS.items()}


# Per-run contact details. A server runs several users' research runs in one
# process, so their contact e-mail / NCBI key cannot live in os.environ; the
# bulk worker thread that fetches a structured paper sets them here instead.
_CONTACT = threading.local()


class contact_credentials:
    """Context manager: use *email* / *ncbi_api_key* for requests on this thread.

    ``None`` values fall back to ``REFCHECKER_CONTACT_EMAIL`` / ``NCBI_API_KEY``.
    """

    def __init__(self, email: Optional[str] = None, ncbi_api_key: Optional[str] = None) -> None:
        self.email = email or None
        self.ncbi_api_key = ncbi_api_key or None
        self._previous: Tuple[Optional[str], Optional[str]] = (None, None)

    def __enter__(self) -> 'contact_credentials':
        self._previous = (getattr(_CONTACT, 'email', None), getattr(_CONTACT, 'ncbi_api_key', None))
        _CONTACT.email, _CONTACT.ncbi_api_key = self.email, self.ncbi_api_key
        return self

    def __exit__(self, *_exc: Any) -> None:
        _CONTACT.email, _CONTACT.ncbi_api_key = self._previous


def _contact_email() -> Optional[str]:
    return getattr(_CONTACT, 'email', None) or os.getenv('REFCHECKER_CONTACT_EMAIL') or None


def _ncbi_api_key() -> Optional[str]:
    return getattr(_CONTACT, 'ncbi_api_key', None) or os.getenv('NCBI_API_KEY') or None


def client_identity() -> str:
    """The User-Agent for bibliographic services: the project, plus the configured contact address."""
    email = _contact_email()
    return 'RefChecker (https://github.com/markrussinovich/refchecker)' + (f'; mailto:{email}' if email else '')


def _http_get(url: str, params: Optional[Dict[str, Any]] = None, *, timeout: float = 30.0, retries: Optional[int] = None,
              session: Any = None) -> Any:
    """GET with per-host throttling and bounded retry on 429, 5xx and network errors.

    Waits honour ``Retry-After`` (up to :data:`RETRY_AFTER_CAP`, a longer one
    ends the attempts) and hold back every thread that uses the host; otherwise
    they back off exponentially with jitter from 2 s. After the last attempt it raises
    :class:`SourceUnavailable` naming the host and what failed (``HTTP 503``,
    ``timeout``, ...), so callers can distinguish "no such record" (a 404
    response is returned) from "could not ask".
    """
    import requests
    from urllib.parse import urlparse

    host = urlparse(url).netloc
    params = dict(params or {})
    email = _contact_email()
    headers = {'User-Agent': client_identity()}
    if email and host in ('api.crossref.org', 'api.openalex.org'):
        params.setdefault('mailto', email)
    if host.endswith('ncbi.nlm.nih.gov'):
        params.setdefault('tool', 'refchecker')
        if email:
            params.setdefault('email', email)
        ncbi_key = _ncbi_api_key()
        if ncbi_key and host == 'eutils.ncbi.nlm.nih.gov':
            params.setdefault('api_key', ncbi_key)
    if host == 'api.openalex.org' and os.getenv('OPENALEX_API_KEY'):
        params.setdefault('api_key', os.getenv('OPENALEX_API_KEY'))

    interval = _HOST_INTERVALS.get(host, 0.2)
    if host == 'eutils.ncbi.nlm.nih.gov' and _ncbi_api_key():
        interval = 0.11
    getter = (session or requests).get
    attempts = max(1, int(retries)) if retries else _source_max_attempts()
    last_error = ''
    only_429 = True
    for attempt in range(attempts):
        retry_after = None
        try:
            if host == CROSSREF_HOST:
                with crossref_slot(bool(email), single_doi='filter' not in params and 'query' not in params):
                    response = getter(url, params=params, headers=headers, timeout=timeout)
            else:
                _THROTTLE.wait(host, interval)
                response = getter(url, params=params, headers=headers, timeout=timeout)
        except Exception as exc:  # network error or timeout
            kind = 'timeout' if 'timeout' in type(exc).__name__.lower() else 'network error'
            last_error = f'{kind} ({type(exc).__name__})'
            only_429 = False
            with _CALL_LOCK:
                _CALL_COUNTS[host]['failed'] += 1
        else:
            if response.status_code == 429 or response.status_code >= 500:
                last_error = f'HTTP {response.status_code}'
                only_429 = only_429 and response.status_code == 429
                with _CALL_LOCK:
                    _CALL_COUNTS[host]['failed'] += 1
                retry_after = response.headers.get('Retry-After') if hasattr(response, 'headers') else None
            else:
                with _CALL_LOCK:
                    _CALL_COUNTS[host]['ok'] += 1
                return response
        asked_to_wait = _parse_retry_after(retry_after)
        if asked_to_wait:
            _THROTTLE.defer(host, min(asked_to_wait, RETRY_AFTER_CAP))
        if asked_to_wait and asked_to_wait > RETRY_AFTER_CAP:
            last_error += f', retry after {int(asked_to_wait)} s'
            break
        if attempt + 1 < attempts:
            _sleep(_retry_delay(attempt, retry_after, base=SOURCE_RETRY_BASE,
                                cap=RETRY_AFTER_CAP if asked_to_wait else SOURCE_RETRY_CAP))
    raise SourceUnavailable(f'{host}: {last_error or "request failed"} after {attempt + 1} attempt(s)',
                            rate_limited=bool(last_error) and only_429)


# ---------------------------------------------------------------------------
# Structured paper object
# ---------------------------------------------------------------------------

class _Published:
    def __init__(self, year: Optional[int]) -> None:
        import datetime
        self.year = int(year) if year else datetime.datetime.now().year


class StructuredPaper:
    """Paper object compatible with the checker's arXiv/local paper interface."""

    is_url = False
    is_latex = False
    is_text_refs = False
    is_bibtex = False
    file_path = None
    pdf_url = None

    def __init__(self, paper_id: str, title: str = '', authors: Optional[List[str]] = None,
                 year: Optional[int] = None, venue: str = '', canonical_url: str = '',
                 doi: str = '', pmid: str = '', pmcid: str = '', openalex_id: str = '') -> None:
        self.external_paper_id = paper_id
        self.title = title or paper_id
        self.authors = list(authors or [])
        self.published = _Published(year)
        self.year_known = bool(year)
        self.venue = venue or ''
        self.canonical_url = canonical_url or ''
        self.doi = doi or ''
        self.pmid = pmid or ''
        self.pmcid = pmcid or ''
        self.openalex_id = openalex_id or ''

    def get_short_id(self) -> str:
        return self.external_paper_id


@dataclass
class StructuredResult:
    paper: StructuredPaper
    references: List[Dict[str, Any]]
    extraction_method: str
    notes: List[str] = field(default_factory=list)


# ---------------------------------------------------------------------------
# JATS (PubMed Central)
# ---------------------------------------------------------------------------

def _local(tag: str) -> str:
    return tag.rsplit('}', 1)[-1] if isinstance(tag, str) else ''


def _text(element: Optional[ET.Element]) -> str:
    if element is None:
        return ''
    return re.sub(r'\s+', ' ', ''.join(element.itertext())).strip()


def _spaced_text(element: Optional[ET.Element]) -> str:
    """Element text with a space between child elements (for raw citation strings)."""
    if element is None:
        return ''
    parts = [piece.strip() for piece in element.itertext()]
    text = ' '.join(piece for piece in parts if piece)
    return re.sub(r'\s+([,.;:)\]])', r'\1', text)


def _undouble(text: str) -> str:
    """Collapse a string that is the same citation written twice (seen in ACM deposits)."""
    text = re.sub(r'\s+', ' ', text or '').strip()
    half = len(text) // 2
    if half > 20:
        for split in range(max(0, half - 3), min(len(text), half + 4)):
            first, second = text[:split].strip(), text[split:].strip()
            if first and first == second:
                return first
    return text


def _find_first(element: ET.Element, *names: str) -> Optional[ET.Element]:
    wanted = set(names)
    for child in element.iter():
        if _local(child.tag) in wanted:
            return child
    return None


def _find_all(element: ET.Element, name: str) -> List[ET.Element]:
    return [child for child in element.iter() if _local(child.tag) == name]


def _jats_names(element: ET.Element) -> List[str]:
    names: List[str] = []
    for child in element.iter():
        tag = _local(child.tag)
        if tag in ('name', 'string-name'):
            surname = _text(_find_first(child, 'surname'))
            given = _text(_find_first(child, 'given-names'))
            if surname or given:
                full = f'{given} {surname}'.strip() if given else surname
            else:
                full = _text(child)
            if full:
                names.append(full)
        elif tag == 'collab':
            collab = _text(child)
            if collab:
                names.append(collab)
    return names


def _extract_year(text: str) -> Optional[int]:
    match = re.search(r'(?<!\d)(1[5-9]\d{2}|20\d{2})(?!\d)', text or '')
    return int(match.group(1)) if match else None


def parse_jats_reference(ref: ET.Element) -> Optional[Dict[str, Any]]:
    """Convert one JATS ``<ref>`` into the checker's reference dict."""
    citation = _find_first(ref, 'element-citation', 'mixed-citation', 'citation', 'nlm-citation')
    if citation is None:
        raw_text = _spaced_text(ref)
        if not raw_text:
            return None
        return {
            'title': '', 'authors': [], 'year': _extract_year(raw_text), 'venue': '', 'journal': '',
            'url': '', 'doi': '', 'type': 'other', 'raw_text': raw_text, 'jats_publication_type': '',
        }

    publication_type = (citation.get('publication-type') or citation.get('citation-type') or '').strip().lower()
    article_title = _text(_find_first(citation, 'article-title'))
    source = _text(_find_first(citation, 'source'))
    chapter_title = _text(_find_first(citation, 'chapter-title'))
    data_title = _text(_find_first(citation, 'data-title'))
    title = article_title or chapter_title or data_title
    venue = source
    is_journal_citation = publication_type in ('journal', 'journal-article', 'article')
    if not title and not is_journal_citation:
        # Books, reports and web pages put the cited work's title in <source>.
        # A journal citation's <source> is the journal: an untitled journal
        # citation keeps an empty title and is identified by its DOI.
        title, venue = source, ''
    if not venue:
        venue = _text(_find_first(citation, 'publisher-name'))

    authors: List[str] = []
    for group in _find_all(citation, 'person-group'):
        if (group.get('person-group-type') or 'author') in ('author', 'allauthors', ''):
            authors.extend(_jats_names(group))
    if not authors:
        authors = _jats_names(citation)
    if _find_first(citation, 'etal') is not None and authors and authors[-1].lower() != 'et al.':
        authors.append('et al.')

    year = _extract_year(_text(_find_first(citation, 'year')))
    doi = pmid = pmcid = arxiv_id = ''
    for pub_id in _find_all(citation, 'pub-id'):
        id_type = (pub_id.get('pub-id-type') or '').lower()
        value = _text(pub_id)
        if id_type == 'doi' and not doi:
            doi = re.sub(r'^https?://(dx\.)?doi\.org/', '', value, flags=re.IGNORECASE)
        elif id_type == 'pmid' and not pmid:
            pmid = value
        elif id_type in ('pmcid', 'pmc') and not pmcid:
            pmcid = value
        elif id_type == 'arxiv' and not arxiv_id:
            arxiv_id = value

    url = ''
    for link in _find_all(citation, 'ext-link') + _find_all(citation, 'uri'):
        href = ''
        for attr, attr_value in link.attrib.items():
            if _local(attr) == 'href':
                href = attr_value
        href = href or _text(link)
        if href.startswith('http'):
            if 'doi.org/' in href and not doi:
                doi = re.sub(r'^https?://(dx\.)?doi\.org/', '', href, flags=re.IGNORECASE)
            elif not url:
                url = href
    raw_text = _spaced_text(citation)
    if not arxiv_id:
        arxiv_match = re.search(r'arxiv[:\s]*(\d{4}\.\d{4,5})', raw_text, re.IGNORECASE)
        if arxiv_match:
            arxiv_id = arxiv_match.group(1)
    if not year:
        year = _extract_year(raw_text) if not title else year

    ref_type = 'non-arxiv'
    if arxiv_id:
        url = url or f'https://arxiv.org/abs/{arxiv_id}'
        ref_type = 'arxiv'
    elif doi:
        url = url or f'https://doi.org/{doi}'
    elif not title:
        ref_type = 'other'

    reference: Dict[str, Any] = {
        'title': title,
        'authors': authors,
        'year': year,
        'venue': venue,
        'journal': venue,
        'url': url,
        'doi': doi,
        'type': ref_type,
        'raw_text': raw_text,
        'jats_publication_type': publication_type,
        # <element-citation> is tagged fields only; its text is not a
        # citation string that could be re-parsed.
        'raw_text_synthesized': _local(citation.tag) == 'element-citation',
        # Kept apart from 'volume'/'pages' so no checker compares them: they
        # feed only the checks of what stands at the cited place.
        'cited_volume': _text(_find_first(citation, 'volume')),
        'cited_first_page': _text(_find_first(citation, 'fpage')),
        'cited_last_page': _text(_find_first(citation, 'lpage')),
        'cited_issue': _text(_find_first(citation, 'issue')),
    }
    if doi:
        reference['doi_source'] = 'cited'
    if pmid:
        reference['pmid'] = pmid
    if pmcid:
        reference['pmcid'] = pmcid
    label = _text(_find_first(ref, 'label'))
    if label:
        reference['label'] = label
    return reference


def parse_jats_article(xml_text: str) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    """Parse JATS XML into ``(paper_metadata, references)``.

    Raises ``ValueError`` when the XML has no ``<article>`` (for example the
    error document PMC returns for articles outside the open-access subset).
    """
    root = ET.fromstring(xml_text)
    article = root if _local(root.tag) == 'article' else _find_first(root, 'article')
    if article is None:
        raise ValueError('No <article> element in JATS response')
    front = _find_first(article, 'front')
    front = front if front is not None else article
    meta: Dict[str, Any] = {
        'title': _text(_find_first(front, 'article-title')),
        'venue': _text(_find_first(front, 'journal-title')),
        'authors': [], 'year': None, 'doi': '', 'pmid': '', 'pmcid': '',
    }
    for group in _find_all(front, 'contrib-group'):
        for contrib in _find_all(group, 'contrib'):
            if (contrib.get('contrib-type') or 'author') == 'author':
                meta['authors'].extend(_jats_names(contrib))
    for article_id in _find_all(front, 'article-id'):
        id_type = (article_id.get('pub-id-type') or '').lower()
        value = _text(article_id)
        if id_type == 'doi':
            meta['doi'] = value
        elif id_type == 'pmid':
            meta['pmid'] = value
        elif id_type in ('pmc', 'pmcid') and not meta['pmcid']:
            meta['pmcid'] = value if value.upper().startswith('PMC') else f'PMC{value}'
    years = []
    for pub_date in _find_all(front, 'pub-date'):
        year = _extract_year(_text(_find_first(pub_date, 'year')))
        if year:
            years.append(year)
    if years:
        meta['year'] = min(years)

    references: List[Dict[str, Any]] = []
    back = _find_first(article, 'back')
    scope = back if back is not None else article
    for ref_list in _find_all(scope, 'ref-list'):
        for ref in ref_list:
            if _local(ref.tag) != 'ref':
                continue
            parsed = parse_jats_reference(ref)
            if parsed:
                references.append(parsed)
        if references:
            break  # nested ref-lists are iterated by the outer one
    return meta, references


def fetch_pmc_jats(pmcid: str, session: Any = None) -> Optional[str]:
    """Download the JATS XML for a PMCID, or None when PMC has no full text."""
    response = _http_get(
        'https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi',
        {'db': 'pmc', 'id': pmcid, 'retmode': 'xml'},
        session=session,
    )
    if response.status_code != 200:
        return None
    text = response.text or ''
    if '<article' not in text:
        return None
    return text


def convert_ids(identifier: str, session: Any = None) -> Dict[str, str]:
    """Map a DOI/PMID/PMCID to its siblings.

    Uses the PMC ID converter, and falls back to E-utilities when the
    converter does not answer (it is served from a different host and is
    sometimes unavailable to automated clients).
    """
    try:
        response = _http_get(
            'https://pmc.ncbi.nlm.nih.gov/tools/idconv/api/v1/articles/',
            {'ids': identifier, 'format': 'json'},
            session=session, retries=2,
        )
    except SourceUnavailable:
        response = None
    if response is not None and response.status_code == 200:
        try:
            records = response.json().get('records') or []
        except ValueError:
            records = []
        if not records or records[0].get('status') == 'error':
            return {}
        record = records[0]
        return {
            'doi': str(record.get('doi') or ''),
            'pmid': str(record.get('pmid') or ''),
            'pmcid': str(record.get('pmcid') or ''),
        }
    return _convert_ids_eutils(identifier, session=session)


def _pmids_for_doi(doi: str, session: Any = None) -> List[str]:
    """The PMIDs of the PubMed records with this DOI."""
    response = _http_get('https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi',
                         {'db': 'pubmed', 'term': f'{doi}[doi]', 'retmode': 'json'}, session=session)
    if response.status_code != 200:
        raise SourceUnavailable(f'eutils.ncbi.nlm.nih.gov: HTTP {response.status_code}', rate_limited=response.status_code == 429)
    try:
        found = (response.json().get('esearchresult') or {}).get('idlist') or []
    except ValueError as exc:
        raise SourceUnavailable('eutils.ncbi.nlm.nih.gov: the answer is not JSON') from exc
    return [str(pmid) for pmid in found]


def _pmid_for_doi(doi: str, session: Any = None) -> str:
    """The PMID of the one PubMed record with this DOI, or '' (none, or several: no guess)."""
    found = _pmids_for_doi(doi, session=session)
    return found[0] if len(found) == 1 else ''


def _convert_ids_eutils(identifier: str, session: Any = None) -> Dict[str, str]:
    """DOI or PMID -> PMCID through E-utilities (esearch, then elink)."""
    base = 'https://eutils.ncbi.nlm.nih.gov/entrez/eutils/'
    doi = identifier if _DOI_RE.match(identifier) else ''
    pmid = identifier if identifier.isdigit() else ''
    if doi:
        pmid = _pmid_for_doi(doi, session=session)
    if not pmid:
        return {}
    response = _http_get(
        base + 'elink.fcgi',
        {'dbfrom': 'pubmed', 'db': 'pmc', 'id': pmid, 'linkname': 'pubmed_pmc', 'retmode': 'json'},
        session=session,
    )
    if response.status_code != 200:
        raise SourceUnavailable(f'eutils.ncbi.nlm.nih.gov: HTTP {response.status_code}', rate_limited=response.status_code == 429)
    pmcid = ''
    try:
        for linkset in response.json().get('linksets') or []:
            for linkset_db in linkset.get('linksetdbs') or []:
                if linkset_db.get('dbto') == 'pmc' and linkset_db.get('links'):
                    pmcid = f"PMC{linkset_db['links'][0]}"
    except ValueError:
        pass
    return {'doi': doi, 'pmid': pmid, 'pmcid': pmcid}


# ---------------------------------------------------------------------------
# Crossref deposited references
# ---------------------------------------------------------------------------

def _assembled_citation(item: Dict[str, Any], author: str, title: str, venue: str) -> str:
    """A readable citation from deposited fields: ``Doe (2020) Title. J Example Med 12(3):300``."""
    volume, issue, page = (str(item.get(key) or '').strip() for key in ('volume', 'issue', 'first-page'))
    place = volume + (f'({issue})' if issue else '') + (f':{page}' if page and (volume or issue) else '')
    if page and not place:
        place = f'p. {page}'
    if title and (venue or place) and title[-1] not in '.?!':
        title += '.'
    year = f"({item.get('year')})" if item.get('year') else ''
    return ' '.join(part for part in (author, year, title, venue, place) if part)


def _crossref_reference(item: Dict[str, Any]) -> Dict[str, Any]:
    unstructured = _undouble(item.get('unstructured') or '')
    title = (item.get('article-title') or '').strip()
    venue = (item.get('journal-title') or '').strip()
    volume_title = (item.get('volume-title') or item.get('series-title') or '').strip()
    if not title and volume_title:
        title, volume_title = volume_title, ''
    if not venue:
        venue = volume_title
    author = (item.get('author') or '').strip()
    year = _extract_year(str(item.get('year') or ''))
    doi = (item.get('DOI') or '').strip()
    raw_text = unstructured or _assembled_citation(item, author, title, venue)
    if not year and unstructured:
        year = _extract_year(unstructured)
    reference: Dict[str, Any] = {
        'title': title,
        # Crossref deposits only the first author for structured references.
        'authors': ([author, 'et al.'] if author else []),
        'year': year,
        'venue': venue,
        'journal': venue,
        'url': f'https://doi.org/{doi}' if doi else '',
        'doi': doi,
        'type': 'non-arxiv' if (title or doi) else 'other',
        'raw_text': raw_text,
        'crossref_doi_asserted_by': item.get('doi-asserted-by', ''),
        'cited_volume': str(item.get('volume') or '').strip(),
        'cited_first_page': str(item.get('first-page') or '').strip(),
        'cited_issue': str(item.get('issue') or '').strip(),
        # No citation string was deposited: raw_text was assembled from the
        # structured fields, so it must not be re-parsed or searched as one.
        'raw_text_synthesized': not unstructured,
        'first_author_only': bool(author),
    }
    return reference


def fetch_crossref_work(doi: str, session: Any = None) -> Optional[Dict[str, Any]]:
    from urllib.parse import quote
    response = _http_get(f'https://api.crossref.org/works/{quote(doi, safe="/")}', session=session)
    if response.status_code != 200:
        return None
    try:
        return response.json().get('message') or None
    except ValueError:
        return None


def _crossref_paper_meta(message: Dict[str, Any]) -> Dict[str, Any]:
    year = None
    for key in ('published-print', 'published-online', 'published', 'issued', 'created'):
        parts = ((message.get(key) or {}).get('date-parts') or [[None]])[0]
        if parts and parts[0]:
            year = int(parts[0])
            break
    authors = [
        ' '.join(part for part in (person.get('given'), person.get('family')) if part) or person.get('name', '')
        for person in (message.get('author') or [])
    ]
    return {
        'title': ' '.join(message.get('title') or [])[:500],
        'venue': ' '.join(message.get('container-title') or []),
        'authors': [author for author in authors if author],
        'year': year,
        'doi': (message.get('DOI') or '').lower(),
        'work_type': message.get('type') or '',
        'page': str(message.get('page') or ''),
    }


# ---------------------------------------------------------------------------
# PubMed reference lists
# ---------------------------------------------------------------------------

def _children(element: ET.Element, name: str) -> List[ET.Element]:
    return [child for child in element if _local(child.tag) == name]


def _article_ids(element: ET.Element) -> Dict[str, str]:
    """``{'doi', 'pubmed', 'pmc'}`` of the element's own ArticleIdList."""
    ids: Dict[str, str] = {}
    for id_list in _children(element, 'ArticleIdList'):
        for article_id in _children(id_list, 'ArticleId'):
            ids.setdefault((article_id.get('IdType') or '').lower(), _text(article_id))
    return ids


def _pubmed_reference(element: ET.Element) -> Optional[Dict[str, Any]]:
    """One ``<Reference>``: its citation text and the ids NLM matched to it."""
    raw_text = ' '.join(filter(None, (_text(citation) for citation in _children(element, 'Citation'))))
    ids = _article_ids(element)
    doi = re.sub(r'^https?://(dx\.)?doi\.org/', '', ids.get('doi', ''), flags=re.IGNORECASE)
    pmid, pmcid = ids.get('pubmed', ''), ids.get('pmc', '')
    if not (raw_text or doi or pmid):
        return None
    reference: Dict[str, Any] = {
        'title': '', 'authors': [], 'year': None, 'venue': '', 'journal': '',
        'url': f'https://doi.org/{doi}' if doi else '', 'doi': doi,
        'type': 'non-arxiv' if (doi or pmid) else 'other', 'raw_text': raw_text,
    }
    if doi:
        reference['doi_source'] = 'pubmed'  # assigned by matching, not written by the authors
    if pmid:
        reference['pmid'] = pmid
    if pmcid:
        reference['pmcid'] = pmcid
    return reference


def parse_pubmed_article(xml_text: str) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    """``(paper_metadata, references)`` of a PubMed record (efetch XML).

    Reference lists can be nested; the order of the record is kept, and so
    are references without ids. Raises ``ValueError`` for XML without an
    article.
    """
    if '<!ENTITY' in xml_text:
        raise ValueError('entity declarations are not accepted')
    root = ET.fromstring(xml_text)
    article = _find_first(root, 'PubmedArticle')
    if article is None:
        raise ValueError('no PubmedArticle in the response')
    citation = _find_first(article, 'MedlineCitation')
    data = next(iter(_children(article, 'PubmedData')), None)
    ids = _article_ids(data) if data is not None else {}
    meta: Dict[str, Any] = {
        'title': _text(_find_first(article, 'ArticleTitle')).rstrip('.'),
        'venue': '', 'authors': [], 'year': None,
        'doi': ids.get('doi', ''), 'pmid': ids.get('pubmed', ''), 'pmcid': ids.get('pmc', ''),
    }
    if citation is not None:
        journal = _find_first(citation, 'Journal')
        if journal is not None:
            meta['venue'] = _text(_find_first(journal, 'Title'))
            meta['year'] = _extract_year(_text(_find_first(journal, 'PubDate')))
        author_list = _find_first(citation, 'AuthorList')
        for author in (_children(author_list, 'Author') if author_list is not None else []):
            name = f"{_text(_find_first(author, 'ForeName'))} {_text(_find_first(author, 'LastName'))}".strip()
            meta['authors'].append(name or _text(_find_first(author, 'CollectiveName')))
        meta['authors'] = [name for name in meta['authors'] if name]

    references: List[Dict[str, Any]] = []

    def _collect(reference_list: ET.Element) -> None:
        for child in reference_list:
            if _local(child.tag) == 'Reference':
                reference = _pubmed_reference(child)
                if reference:
                    references.append(reference)
            elif _local(child.tag) == 'ReferenceList':
                _collect(child)

    for reference_list in (_children(data, 'ReferenceList') if data is not None else []):
        _collect(reference_list)
    return meta, references


def fetch_pubmed_article(pmid: str, session: Any = None) -> Optional[str]:
    """The PubMed record of *pmid* as XML, or None when there is none."""
    response = _http_get(
        'https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi',
        {'db': 'pubmed', 'id': pmid, 'retmode': 'xml'}, session=session,
    )
    if response.status_code != 200:
        raise SourceUnavailable(f'eutils.ncbi.nlm.nih.gov: HTTP {response.status_code}', rate_limited=response.status_code == 429)
    text = response.text or ''
    # "<PubmedArticleSet>" alone is an answer without a record.
    return text if re.search(r'<PubmedArticle[\s>]', text) else None


# ---------------------------------------------------------------------------
# OpenAlex
# ---------------------------------------------------------------------------

_OPENALEX_SELECT = 'id,doi,title,publication_year,authorships,primary_location,ids,type'


def fetch_openalex_work(work_ref: str, session: Any = None) -> Optional[Dict[str, Any]]:
    """Fetch one OpenAlex work. *work_ref* is ``W…``, ``doi:…`` or ``pmid:…``."""
    response = _http_get(
        f'https://api.openalex.org/works/{work_ref}',
        {'select': _OPENALEX_SELECT + ',referenced_works'},
        session=session,
    )
    if response.status_code != 200:
        return None
    try:
        return response.json()
    except ValueError:
        return None


def _openalex_meta(work: Dict[str, Any]) -> Dict[str, Any]:
    source = ((work.get('primary_location') or {}).get('source') or {})
    ids = work.get('ids') or {}
    return {
        'title': work.get('title') or '',
        'venue': source.get('display_name') or '',
        'authors': [
            (authorship.get('author') or {}).get('display_name', '')
            for authorship in (work.get('authorships') or [])
            if (authorship.get('author') or {}).get('display_name')
        ],
        'year': work.get('publication_year'),
        'doi': re.sub(r'^https?://doi\.org/', '', work.get('doi') or '', flags=re.IGNORECASE).lower(),
        'pmid': (ids.get('pmid') or '').rsplit('/', 1)[-1],
        'pmcid': (ids.get('pmcid') or '').rsplit('/', 1)[-1],
        'openalex_id': (work.get('id') or '').rsplit('/', 1)[-1],
        'work_type': work.get('type') or '',
    }


def fetch_openalex_references(work: Dict[str, Any], session: Any = None) -> List[Dict[str, Any]]:
    """Materialise ``referenced_works`` into reference dicts (resolved works only)."""
    ids = [ref.rsplit('/', 1)[-1] for ref in (work.get('referenced_works') or [])]
    by_id: Dict[str, Dict[str, Any]] = {}
    for start in range(0, len(ids), 50):
        chunk = ids[start:start + 50]
        response = _http_get(
            'https://api.openalex.org/works',
            {'filter': 'openalex:' + '|'.join(chunk), 'per-page': 50, 'select': _OPENALEX_SELECT},
            session=session,
        )
        if response.status_code != 200:
            raise SourceUnavailable(f'api.openalex.org: HTTP {response.status_code}', rate_limited=response.status_code == 429)
        for item in (response.json().get('results') or []):
            by_id[(item.get('id') or '').rsplit('/', 1)[-1]] = item
    references: List[Dict[str, Any]] = []
    for work_id in ids:
        item = by_id.get(work_id)
        if not item:
            continue
        meta = _openalex_meta(item)
        doi = meta['doi']
        references.append({
            'title': meta['title'],
            'authors': meta['authors'],
            'year': meta['year'],
            'venue': meta['venue'],
            'journal': meta['venue'],
            'url': f'https://doi.org/{doi}' if doi else (item.get('id') or ''),
            'doi': doi,
            'type': 'non-arxiv',
            'raw_text': '',
            'openalex_id': work_id,
        })
    return references


# ---------------------------------------------------------------------------
# Orchestration
# ---------------------------------------------------------------------------

def _paper_from_meta(paper_id: str, meta: Dict[str, Any], canonical_url: str) -> StructuredPaper:
    return StructuredPaper(
        paper_id=paper_id,
        title=meta.get('title') or '',
        authors=meta.get('authors') or [],
        year=meta.get('year'),
        venue=meta.get('venue') or '',
        canonical_url=canonical_url,
        doi=meta.get('doi') or '',
        pmid=meta.get('pmid') or '',
        pmcid=meta.get('pmcid') or '',
        openalex_id=meta.get('openalex_id') or '',
    )


def fetch_structured_paper(
    spec_type: str,
    identifier: str,
    sources: Sequence[str] = DEFAULT_STRUCTURED_SOURCES,
    session: Any = None,
) -> StructuredResult:
    """Resolve a DOI/PMID/PMCID/OpenAlex id to a structured reference list.

    Tries the enabled sources in the order given (default: JATS, then
    Crossref) and returns the first that yields references. Raises ``LookupError`` when the
    paper is known but no enabled source has a reference list, and
    :class:`SourceUnavailable` when every attempt failed for transport
    reasons (so the caller can report "could not check", not "no references").
    """
    if spec_type not in STRUCTURED_SPEC_TYPES:
        raise ValueError(f'Not a structured identifier type: {spec_type}')
    sources = tuple(sources)
    notes: List[str] = []
    unavailable: List[SourceUnavailable] = []
    doi = identifier if spec_type == SPEC_DOI else ''
    pmid = identifier if spec_type == SPEC_PMID else ''
    pmcid = identifier if spec_type == SPEC_PMCID else ''
    openalex_id = identifier if spec_type == SPEC_OPENALEX else ''
    paper_id = canonical_spec(spec_type, identifier)
    fallback_meta: Dict[str, Any] = {}
    openalex_work: Optional[Dict[str, Any]] = None

    def _absorb(meta: Dict[str, Any], overwrite: bool = False) -> None:
        # Keep every source's work type: Crossref may say journal-article
        # where OpenAlex knows the item is an erratum.
        work_type = (meta.get('work_type') or '').lower()
        if work_type and work_type not in fallback_meta.setdefault('work_types', []):
            fallback_meta['work_types'].append(work_type)
        fallback_meta.update({
            key: value for key, value in meta.items() if value and (overwrite or not fallback_meta.get(key))
        })

    def _load_openalex() -> Optional[Dict[str, Any]]:
        nonlocal openalex_work, doi, pmid, pmcid
        if openalex_work is not None:
            return openalex_work
        ref = openalex_id or (f'doi:{doi}' if doi else (f'pmid:{pmid}' if pmid else (f'pmcid:{pmcid}' if pmcid else '')))
        if not ref:
            return None
        try:
            openalex_work = fetch_openalex_work(ref, session=session)
        except SourceUnavailable as exc:
            unavailable.append(exc)
            return None
        if openalex_work:
            meta = _openalex_meta(openalex_work)
            _absorb(meta)
            doi = doi or meta['doi']
            pmid = pmid or meta['pmid']
            pmcid = pmcid or meta['pmcid']
        return openalex_work

    # An OpenAlex id carries no other identifier, so resolve it first.
    if spec_type == SPEC_OPENALEX:
        _load_openalex()

    def _try_pmc_jats() -> Optional[StructuredResult]:
        nonlocal doi, pmid, pmcid
        if not pmcid and (doi or pmid):
            try:
                mapped = convert_ids(doi or pmid, session=session)
                pmcid = mapped.get('pmcid') or ''
                doi = doi or mapped.get('doi') or ''
                pmid = pmid or mapped.get('pmid') or ''
            except SourceUnavailable as exc:
                unavailable.append(exc)
        if pmcid:
            try:
                xml_text = fetch_pmc_jats(pmcid, session=session)
            except SourceUnavailable as exc:
                unavailable.append(exc)
                xml_text = None
            if xml_text:
                try:
                    meta, references = parse_jats_article(xml_text)
                except (ET.ParseError, ValueError) as exc:
                    notes.append(f'pmc_jats: unparseable XML ({exc})')
                    references, meta = [], {}
                if references:
                    meta.setdefault('pmcid', pmcid)
                    meta['pmcid'] = meta.get('pmcid') or pmcid
                    meta['doi'] = meta.get('doi') or doi
                    meta['pmid'] = meta.get('pmid') or pmid
                    url = f'https://pmc.ncbi.nlm.nih.gov/articles/{pmcid}/'
                    return StructuredResult(_paper_from_meta(paper_id, meta, url), references, METHOD_PMC_JATS, notes)
                if meta:
                    _absorb(meta, overwrite=True)
                    notes.append('pmc_jats: article has no reference list in PMC')
            else:
                notes.append('pmc_jats: no full text available from PMC for this article')
        else:
            notes.append('pmc_jats: article is not in PubMed Central')
        return None

    def _try_crossref() -> Optional[StructuredResult]:
        if not doi:
            _load_openalex()
        if doi:
            try:
                message = fetch_crossref_work(doi, session=session)
            except SourceUnavailable as exc:
                unavailable.append(exc)
                message = None
            if message:
                meta = _crossref_paper_meta(message)
                _absorb(meta)
                deposited = message.get('reference') or []
                if deposited:
                    references = [_crossref_reference(item) for item in deposited]
                    blank = [ref for ref in references if not (ref['title'] or ref['doi'] or ref['raw_text'])]
                    if blank:
                        notes.append(f'crossref_deposited: {len(blank)} deposited reference(s) had no content and were dropped')
                        references = [ref for ref in references if ref not in blank]
                    meta['pmid'], meta['pmcid'] = pmid, pmcid
                    return StructuredResult(
                        _paper_from_meta(paper_id, meta, f'https://doi.org/{doi}'), references, METHOD_CROSSREF, notes,
                    )
                notes.append('crossref_deposited: publisher deposited no references for this DOI')
            elif not unavailable:
                notes.append('crossref_deposited: DOI not registered with Crossref')
        else:
            notes.append('crossref_deposited: no DOI known for this article')
        return None

    pubmed_result: Optional[Tuple[Dict[str, Any], List[Dict[str, Any]]]] = None

    pubmed_absent = 'article is not in PubMed'

    def _load_pubmed() -> Optional[Tuple[Dict[str, Any], List[Dict[str, Any]]]]:
        """``(meta, references)`` of the article's PubMed record, asked for once."""
        nonlocal pmid, pubmed_result, pubmed_absent
        if pubmed_result is not None:
            return pubmed_result
        if not pmid and not doi and pmcid:
            pmid = convert_ids(pmcid, session=session).get('pmid') or ''
        if not pmid and doi:
            found = _pmids_for_doi(doi, session=session)
            if len(found) > 1:
                pubmed_absent = f'{len(found)} PubMed records have this DOI, so none was used'
            pmid = found[0] if len(found) == 1 else ''
        xml_text = fetch_pubmed_article(pmid, session=session) if pmid else None
        if xml_text:
            pubmed_result = parse_pubmed_article(xml_text)
        return pubmed_result

    def _try_pubmed() -> Optional[StructuredResult]:
        try:
            loaded = _load_pubmed()
        except SourceUnavailable as exc:
            unavailable.append(exc)
            return None
        except (ET.ParseError, ValueError) as exc:
            notes.append(f'pubmed_reference_list: unparseable XML ({exc})')
            return None
        if loaded is None:
            notes.append(f'pubmed_reference_list: {pubmed_absent}')
            return None
        meta, references = loaded
        _absorb(meta)
        if not references:
            notes.append('pubmed_reference_list: PubMed has no reference list for this article')
            return None
        meta = dict(meta, doi=meta.get('doi') or doi, pmid=meta.get('pmid') or pmid, pmcid=meta.get('pmcid') or pmcid)
        url = f"https://pubmed.ncbi.nlm.nih.gov/{meta['pmid']}/"
        return StructuredResult(_paper_from_meta(paper_id, meta, url), references, METHOD_PUBMED, notes)

    def _compare_with_pubmed(result: StructuredResult) -> None:
        """Note both counts when PubMed's list and the one used differ. The lists are never merged."""
        try:
            loaded = _load_pubmed()
        except (SourceUnavailable, ET.ParseError, ValueError) as exc:
            result.notes.append(f'pubmed_reference_list: could not be read for the count comparison ({exc})')
            return
        if loaded is None:
            result.notes.append(f'pubmed_reference_list: {pubmed_absent}')
            return
        used, listed = len(result.references), len(loaded[1])
        if not listed:
            result.notes.append('pubmed_reference_list: PubMed has no reference list for this article')
        elif listed != used:
            result.notes.append(f'reference counts differ: {result.extraction_method} has {used}, '
                                f'pubmed_reference_list has {listed}; either list may be partial')

    def _try_openalex() -> Optional[StructuredResult]:
        work = _load_openalex()
        if work and work.get('referenced_works'):
            try:
                references = fetch_openalex_references(work, session=session)
            except SourceUnavailable as exc:
                unavailable.append(exc)
                references = []
            if references:
                meta = _openalex_meta(work)
                notes.append(
                    'openalex_referenced_works lists only references OpenAlex resolved to a real work; '
                    'fabricated references cannot appear, so do not use this paper for fabrication rates'
                )
                url = f'https://doi.org/{meta["doi"]}' if meta['doi'] else (work.get('id') or '')
                return StructuredResult(_paper_from_meta(paper_id, meta, url), references, METHOD_OPENALEX, notes)
        elif work is not None:
            notes.append('openalex_referenced_works: OpenAlex has no outgoing citations for this work')
        return None

    attempts = {
        METHOD_PMC_JATS: _try_pmc_jats,
        METHOD_CROSSREF: _try_crossref,
        METHOD_PUBMED: _try_pubmed,
        METHOD_OPENALEX: _try_openalex,
    }
    # In the order given (``--structured-sources crossref,jats`` asks Crossref
    # first); the first source with a reference list wins.
    for method in sources:
        attempt = attempts.get(method)
        if attempt is None:
            continue
        result = attempt()
        if result is not None:
            if method in DEPOSITED_METHODS:
                for reference in result.references:
                    reference['deposit_source'] = method
            if METHOD_PUBMED in sources and method != METHOD_PUBMED:
                _compare_with_pubmed(result)
            return result

    detail = '; '.join(notes) or 'no structured source enabled'
    if unavailable:
        raise SourceUnavailable(
            f'Could not retrieve a structured reference list for {paper_id}: '
            + '; '.join(dict.fromkeys(str(exc) for exc in unavailable)) + (f' ({detail})' if notes else ''),
            rate_limited=all(getattr(exc, 'rate_limited', False) for exc in unavailable),
        )
    why = _no_references_expected(fallback_meta)
    if why:
        raise NoReferencesExpected(f'{paper_id} is {why}, a kind of item that normally has no reference list: {detail}')
    raise LookupError(f'No structured reference list available for {paper_id}: {detail}')


# Anchored at the start, so "Correction of scoliosis ..." does not match.
_CORRECTION_NOTICE_TITLE = re.compile(
    r'^\s*(?:erratum|corrigendum)\b|^\s*correction\s*(?:$|:|to\b)', re.IGNORECASE,
)
_E_PAGE_SUFFIX = re.compile(r'\.e\d+$', re.IGNORECASE)
_PREFIXED_PAGE = re.compile(r'^([A-Za-z])(\d+)$')


def _reference_free_extent(page: str) -> str:
    """Describe a page field typical of items without references, or ''.

    Matches:
    - one printed page: "112-112", or "2051-2051.e1" (a printed page plus an
      online e-page);
    - a supplement page or two-page supplement range: "S12", "S90-S91"
      (meeting abstracts);
    - front-matter pages: "A4", "A4-A8".

    Deliberately narrow: a lone "e45" or "1234" is usually an electronic
    article number, "1123-45" an abbreviated range, and a longer "S" range a
    full supplement article, all of which can have references.
    """
    page = (page or '').strip()
    if not page:
        return ''
    parts = [_E_PAGE_SUFFIX.sub('', part.strip()) for part in re.split(r'[-–—]', page) if part.strip()]
    if len(parts) == 2 and parts[0].lower() == parts[1].lower():
        return f'a single page ({page})'
    first = _PREFIXED_PAGE.match(parts[0]) if parts else None
    if not first or first.group(1).lower() not in ('s', 'a') or len(parts) > 2:
        return ''
    prefix, start = first.group(1).lower(), int(first.group(2))
    end = start
    if len(parts) == 2:
        tail = _PREFIXED_PAGE.match(parts[1])
        if tail and tail.group(1).lower() == prefix:
            end = int(tail.group(2))
        elif parts[1].isdigit():
            end = int(parts[1])
        else:
            return ''
        if end < start:
            return ''
    if prefix == 'a':
        return f'front matter (page {page})'
    if end - start <= 1:
        return f'a supplement abstract (page {page})'
    return ''


def _no_references_expected(meta: Dict[str, Any]) -> str:
    """Why an item without a reference list probably never had one, or ''.

    Uses the work type from any source (Crossref or OpenAlex), a correction
    notice title, and a single-page extent, as for errata, notices and
    meeting abstracts.
    """
    work_types = list(meta.get('work_types') or []) + [meta.get('work_type') or '']
    for work_type in work_types:
        work_type = work_type.lower()
        if work_type in NO_REFERENCE_WORK_TYPES:
            return f'registered as type "{work_type}"'
    if _CORRECTION_NOTICE_TITLE.match(meta.get('title') or ''):
        return 'a correction notice (titled "{}")'.format((meta.get('title') or '').strip()[:80])
    return _reference_free_extent(meta.get('page') or '')
