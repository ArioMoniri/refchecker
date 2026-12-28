"""Per-source answer states for one reference lookup.

The verification core asks several bibliographic sources about a reference.
Reports that separate "not found" from "could not check" need to know, for
each source, what actually happened. This module defines that vocabulary and
the helpers that count it, shared by the hybrid checker (which records the
states) and the research export (which turns them into ``outcome``,
``n_sources_negative`` and the ``source_answers`` column).

States
------
``matched``
    The source returned the record the checker accepted.
``found``
    The source returned a record, but another source's record was used.
``negative``
    The source was called and gave a valid answer without a match.
``failed``
    The source was called and could not answer: rate limit, timeout,
    server error, network error. The reason is kept.
``not_applicable``
    The source cannot hold this kind of reference (for example DataCite for a
    reference without a DOI, or a proceedings index for another venue), so
    it was not called.
``skipped``
    The source was not called for another reason (for example the local
    database already answered for it, or its search endpoint is unusable).

Only ``negative`` counts as evidence that a work does not exist, and only
``failed`` makes an unmatched reference indeterminate. ``not_applicable`` and
``skipped`` count as neither.
"""

from __future__ import annotations

from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

STATE_MATCHED = 'matched'
STATE_FOUND = 'found'
STATE_NEGATIVE = 'negative'
STATE_FAILED = 'failed'
STATE_NOT_APPLICABLE = 'not_applicable'
STATE_SKIPPED = 'skipped'

SOURCE_STATES = (STATE_MATCHED, STATE_FOUND, STATE_NEGATIVE, STATE_FAILED, STATE_NOT_APPLICABLE, STATE_SKIPPED)
# States of a source that was actually called.
CALLED_STATES = frozenset({STATE_MATCHED, STATE_FOUND, STATE_NEGATIVE, STATE_FAILED})

# Source names as they appear in traces, ``sources_queried`` and
# ``source_answers``. ``local_<db>`` names are the local database snapshots.
KNOWN_SOURCES = (
    'semantic_scholar', 'crossref', 'openalex', 'pubmed', 'dblp', 'acl_anthology', 'openreview',
    'arxiv_citation', 'official_proceedings', 'institutional_reports', 'datacite', 'paperclip',
    'local_s2', 'local_openalex', 'local_crossref', 'local_dblp', 'local_acl',
    'europe_pmc', 'open_library',
)
# Off unless turned on (refchecker.checkers.extra_sources). Their negatives
# count toward --not-found-min-sources only when --not-found-sources names them.
OPTIONAL_SOURCES = frozenset({'europe_pmc', 'open_library'})
_SOURCE_ALIASES = {
    'arxiv': 'arxiv_citation', 's2': 'semantic_scholar', 'semanticscholar': 'semantic_scholar',
    'acl': 'acl_anthology', 'medline': 'pubmed', 'ncbi': 'pubmed',
    'europepmc': 'europe_pmc', 'openlibrary': 'open_library',
}

# Indexes whose coverage is limited to computer science and computational
# linguistics: a negative answer from them says little about a work from
# another field (see docs/RESEARCH.md).
DOMAIN_LIMITED_SOURCES = frozenset({
    'dblp', 'acl_anthology', 'official_proceedings', 'openreview', 'local_dblp', 'local_acl',
})


class SourceUnavailableError(Exception):
    """Raised by a checker whose source cannot answer any query at all.

    The hybrid checker records the source as ``skipped`` with this message,
    never as a negative answer.
    """


def parse_source_list(value: Any) -> Tuple[str, ...]:
    """Parse ``--not-found-sources``: a comma-separated list of source names.

    Accepts the names in :data:`KNOWN_SOURCES` and a few aliases (``arxiv``,
    ``s2``, ``acl``, ``medline``). Returns an empty tuple for an empty value.
    Raises ``ValueError`` naming the unknown entries.
    """
    if value is None:
        return ()
    if isinstance(value, str):
        items = value.split(',')
    else:
        items = list(value)
    names: List[str] = []
    unknown: List[str] = []
    for item in items:
        name = str(item).strip().lower().replace('-', '_').replace(' ', '_')
        if not name:
            continue
        name = _SOURCE_ALIASES.get(name, name)
        if name not in KNOWN_SOURCES:
            unknown.append(str(item).strip())
            continue
        if name not in names:
            names.append(name)
    if unknown:
        raise ValueError(
            f"--not-found-sources: unknown source(s) {', '.join(unknown)}; "
            f"choose from {', '.join(KNOWN_SOURCES)}"
        )
    return tuple(names)


def normalize_failure_reason(failure_type: str) -> str:
    """Short, stable failure reason for ``failed(<reason>)``."""
    reason = (failure_type or '').strip().lower()
    return {
        'throttled': 'rate_limited',
        'rate_limit': 'rate_limited',
        '429': 'rate_limited',
        'other': 'error',
        '': 'error',
    }.get(reason, reason)


def answers_from_trace(trace: Optional[Mapping[str, Any]]) -> Dict[str, Dict[str, str]]:
    """``{source: {'state', 'reason'}}`` for a ``_source_trace``.

    Traces written before per-source states existed only list ``queried``
    and ``failed``; for those every queried source that did not fail is
    taken as a negative answer (the old, optimistic reading).
    """
    trace = trace or {}
    answers = trace.get('answers')
    if isinstance(answers, Mapping) and answers:
        result: Dict[str, Dict[str, str]] = {}
        for name, entry in answers.items():
            if isinstance(entry, Mapping):
                result[str(name)] = {'state': str(entry.get('state') or ''), 'reason': str(entry.get('reason') or '')}
            else:
                result[str(name)] = {'state': str(entry or ''), 'reason': ''}
        return result
    result = {}
    failed = {}
    for item in trace.get('failed') or []:
        if isinstance(item, Mapping) and item.get('name'):
            failed[str(item['name'])] = normalize_failure_reason(str(item.get('failure_type') or item.get('reason') or ''))
    for name in trace.get('queried') or []:
        name = str(name)
        if name in failed:
            result[name] = {'state': STATE_FAILED, 'reason': failed[name]}
        else:
            result[name] = {'state': STATE_NEGATIVE, 'reason': ''}
    for name, reason in failed.items():
        result.setdefault(name, {'state': STATE_FAILED, 'reason': reason})
    return result


def count_states(answers: Mapping[str, Mapping[str, str]], sources: Optional[Iterable[str]] = None) -> Dict[str, int]:
    """Count answers per state, optionally only for *sources*."""
    allowed = set(sources) if sources else None
    counts = {state: 0 for state in SOURCE_STATES}
    for name, entry in answers.items():
        if allowed is not None and name not in allowed:
            continue
        state = entry.get('state', '')
        if state in counts:
            counts[state] += 1
    return counts


def called_sources(answers: Mapping[str, Mapping[str, str]]) -> List[str]:
    return [name for name, entry in answers.items() if entry.get('state') in CALLED_STATES]


def failed_sources(answers: Mapping[str, Mapping[str, str]]) -> List[Dict[str, str]]:
    return [
        {'name': name, 'reason': entry.get('reason') or 'error'}
        for name, entry in answers.items() if entry.get('state') == STATE_FAILED
    ]


def negative_sources(answers: Mapping[str, Mapping[str, str]], sources: Optional[Sequence[str]] = None) -> List[str]:
    allowed = set(sources) if sources else None
    return [
        name for name, entry in answers.items()
        if entry.get('state') == STATE_NEGATIVE and (allowed is None or name in allowed)
    ]


def counted_negative_sources(answers: Mapping[str, Mapping[str, str]], sources: Optional[Sequence[str]] = None) -> List[str]:
    """Negatives that count toward ``--not-found-min-sources``."""
    if sources:
        return negative_sources(answers, sources)
    return [name for name in negative_sources(answers) if name not in OPTIONAL_SOURCES]


def format_source_answers(answers: Mapping[str, Mapping[str, str]]) -> str:
    """``crossref:negative; semantic_scholar:failed(rate_limited); datacite:not_applicable``."""
    parts = []
    for name, entry in answers.items():
        state = entry.get('state') or ''
        reason = entry.get('reason') or ''
        parts.append(f'{name}:{state}({reason})' if reason and state in (STATE_FAILED, STATE_SKIPPED, STATE_NOT_APPLICABLE)
                     else f'{name}:{state}')
    return '; '.join(parts)


# ---------------------------------------------------------------------------
# Per-source query log
# ---------------------------------------------------------------------------
#
# Each source's search entry points are wrapped with :func:`logs_query`, which
# appends ``{source, kind, query, hits}`` to the log of the verification
# running on this thread (the hybrid checker opens it, binds it into its pool
# threads and stamps it onto ``_source_trace['queries']``). Outside a traced
# verification nothing is recorded. The log never changes a lookup: an audit
# can see what was asked and how many records came back, so a negative answer
# can be confirmed. A lookup that raised is logged with ``hits = None``; some
# sources report failures by returning an empty list, so ``hits = 0`` is a
# negative only where ``source_answers`` says ``negative``.

import functools
import threading

_QUERY_LOCAL = threading.local()
#: Most queries kept per reference, and longest query text kept.
MAX_LOGGED_QUERIES = 40
MAX_QUERY_LENGTH = 300


def open_query_log() -> List[Dict[str, Any]]:
    """Start a query log for the verification running on this thread."""
    log: List[Dict[str, Any]] = []
    _QUERY_LOCAL.log = log
    return log


def current_query_log() -> Optional[List[Dict[str, Any]]]:
    return getattr(_QUERY_LOCAL, 'log', None)


def bind_query_log(log: Optional[List[Dict[str, Any]]]) -> Optional[List[Dict[str, Any]]]:
    """Make *log* this thread's query log; returns the previous one."""
    previous = getattr(_QUERY_LOCAL, 'log', None)
    _QUERY_LOCAL.log = log
    return previous


#: Records kept per logged query for the near-miss diagnostics.
MAX_CANDIDATES_PER_QUERY = 3


def note_query(source: str, kind: str, query: Any, hits: Optional[int],
               candidates: Optional[List[Dict[str, Any]]] = None) -> None:
    log = getattr(_QUERY_LOCAL, 'log', None)
    if log is None or len(log) >= MAX_LOGGED_QUERIES:
        return
    if isinstance(query, (list, tuple)):
        query = ','.join(str(part) for part in query)
    entry: Dict[str, Any] = {'source': source, 'kind': kind, 'query': str(query or '')[:MAX_QUERY_LENGTH], 'hits': hits}
    if candidates:
        entry['candidates'] = candidates[:MAX_CANDIDATES_PER_QUERY]
    log.append(entry)


def _hit_count(result: Any) -> int:
    if result is None:
        return 0
    if isinstance(result, (list, tuple)):
        return len(result)
    if isinstance(result, dict):
        return 1 if result else 0
    return 1


def _text(value: Any) -> str:
    if isinstance(value, (list, tuple)):
        value = value[0] if value else ''
    if isinstance(value, dict):
        value = value.get('text') or value.get('name') or value.get('display_name') or ''
    return str(value or '').strip()


def _author_names(record: Mapping[str, Any]) -> List[str]:
    names: List[str] = []
    raw = record.get('authors')
    if isinstance(raw, dict):  # DBLP: {'author': [{'text': ...}]}
        raw = raw.get('author')
        raw = raw if isinstance(raw, list) else [raw]
    for author in raw or record.get('author') or []:
        if isinstance(author, str):
            name = author
        elif isinstance(author, dict):
            name = (author.get('name') or author.get('text') or author.get('display_name')
                    or ' '.join(part for part in (author.get('given'), author.get('family')) if part))
        else:
            name = ''
        if name:
            names.append(str(name).strip())
    for authorship in record.get('authorships') or []:  # OpenAlex
        name = ((authorship or {}).get('author') or {}).get('display_name')
        if name:
            names.append(str(name).strip())
    return names


def _year(record: Mapping[str, Any]) -> Optional[int]:
    for value in (record.get('year'), record.get('publication_year')):
        try:
            if value:
                return int(str(value)[:4])
        except ValueError:
            pass
    for key in ('issued', 'published-print', 'published-online', 'published'):
        parts = (record.get(key) or {}).get('date-parts') if isinstance(record.get(key), dict) else None
        if parts and parts[0] and parts[0][0]:
            try:
                return int(parts[0][0])
            except (TypeError, ValueError):
                pass
    return None


def candidate_summary(record: Any) -> Optional[Dict[str, Any]]:
    """A compact, source-independent view of one returned record (or None)."""
    if not isinstance(record, dict):
        return None
    if isinstance(record.get('info'), dict):  # DBLP hit
        record = record['info']
    title = _text(record.get('title') or record.get('display_name'))
    if not title:
        return None
    location = (record.get('primary_location') or {}).get('source') or {}
    venue = _text(record.get('venue') or record.get('journal') or record.get('fulljournalname')
                  or record.get('container-title') or (location.get('display_name') if isinstance(location, dict) else ''))
    external = record.get('externalIds') if isinstance(record.get('externalIds'), dict) else {}
    doi = _text(record.get('doi') or record.get('DOI') or external.get('DOI'))
    doi = doi.lower().replace('https://doi.org/', '')
    return {
        'title': title[:300],
        'authors': _author_names(record)[:3],
        'year': _year(record),
        'venue': venue[:200],
        'volume': _text(record.get('volume'))[:20],
        'pages': _text(record.get('pages') or record.get('page'))[:30],
        'id': doi or _text(record.get('pmid') or record.get('paperId') or record.get('id'))[:100],
    }


def _candidates(result: Any) -> List[Dict[str, Any]]:
    records = result if isinstance(result, (list, tuple)) else ([result] if isinstance(result, dict) else [])
    summaries = []
    for record in records[:MAX_CANDIDATES_PER_QUERY]:
        summary = candidate_summary(record)
        if summary:
            summaries.append(summary)
    return summaries


def logs_query(source: str, kind: str):
    """Decorator for a source method whose first argument is the query string."""
    def wrap(fn):
        @functools.wraps(fn)
        def run(self, query, *args, **kwargs):
            if getattr(_QUERY_LOCAL, 'log', None) is None:
                return fn(self, query, *args, **kwargs)
            try:
                result = fn(self, query, *args, **kwargs)
            except BaseException:
                note_query(source, kind, query, None)
                raise
            try:
                candidates = _candidates(result)
            except Exception:  # the log must never affect a lookup
                candidates = []
            note_query(source, kind, query, _hit_count(result), candidates)
            return result
        return run
    return wrap


def format_queries(queries: Optional[Sequence[Mapping[str, Any]]]) -> str:
    """``pubmed/esearch: <query> -> 0; crossref/search: <query> -> 5`` (``failed`` when it raised)."""
    parts = []
    for entry in queries or []:
        hits = entry.get('hits')
        parts.append(f"{entry.get('source')}/{entry.get('kind')}: {entry.get('query')} -> "
                     f"{'failed' if hits is None else hits}")
    return '; '.join(parts)


def parse_source_answers(text: str) -> Dict[str, Dict[str, str]]:
    """Inverse of :func:`format_source_answers` (for re-scoring an exported CSV)."""
    answers: Dict[str, Dict[str, str]] = {}
    for part in (text or '').split(';'):
        part = part.strip()
        if not part or ':' not in part:
            continue
        name, state = part.split(':', 1)
        reason = ''
        if state.endswith(')') and '(' in state:
            state, reason = state[:-1].split('(', 1)
        answers[name.strip()] = {'state': state.strip(), 'reason': reason.strip()}
    return answers


# Signs that a reference belongs to computer science (or computational work in
# another field), so a CS index may well hold it even when it also reads as
# biomedical: medical imaging at MICCAI, bioinformatics, machine learning.
_COMPUTING_RE = None


def _computing_pattern():
    global _COMPUTING_RE
    if _COMPUTING_RE is None:
        import re
        _COMPUTING_RE = re.compile(
            r'\b(comput\w*|algorithm\w*|software|machine\s+learning|deep\s+learning|neural\s+net\w*|'
            r'artificial\s+intelligence|informatics|bioinformatics|ieee|acm|arxiv|lncs|lecture\s+notes\s+in|'
            r'miccai|neurips|nips|icml|iclr|cvpr|iccv|eccv|aaai|ijcai|kdd|sigir|emnlp|robot\w*|'
            r'computer\s+vision|pattern\s+recognition|image\s+(?:processing|analysis)|'
            r'natural\s+language|language\s+models?|data\s+mining|cryptograph\w*|database\w*)\b',
            re.IGNORECASE,
        )
    return _COMPUTING_RE


def outside_computer_science(reference: Mapping[str, Any]) -> bool:
    """True when *reference* clearly lies outside computer science.

    Used to mark the computer-science indexes (:data:`DOMAIN_LIMITED_SOURCES`)
    ``not_applicable(non_cs_venue)`` instead of asking them: their "no match"
    says nothing about, say, a clinical journal article. The test is
    conservative: the reference must read as biomedical (the same
    ``looks_biomedical`` heuristic that orders PubMed early) and show no
    sign of computing in its title, venue or identifiers.
    """
    if not isinstance(reference, Mapping):
        return False
    try:
        from refchecker.checkers.pubmed import looks_biomedical
    except Exception:  # pragma: no cover - partial installs
        return False
    if not looks_biomedical(dict(reference)):
        return False
    if reference.get('type') == 'arxiv' or reference.get('arxiv_id'):
        return False
    text = ' '.join(str(reference.get(key) or '') for key in ('venue', 'journal', 'title', 'url', 'raw_text'))
    return not _computing_pattern().search(text)
