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
)
_SOURCE_ALIASES = {
    'arxiv': 'arxiv_citation', 's2': 'semantic_scholar', 'semanticscholar': 'semantic_scholar',
    'acl': 'acl_anthology', 'medline': 'pubmed', 'ncbi': 'pubmed',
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


def format_source_answers(answers: Mapping[str, Mapping[str, str]]) -> str:
    """``crossref:negative; semantic_scholar:failed(rate_limited); datacite:not_applicable``."""
    parts = []
    for name, entry in answers.items():
        state = entry.get('state') or ''
        reason = entry.get('reason') or ''
        parts.append(f'{name}:{state}({reason})' if reason and state in (STATE_FAILED, STATE_SKIPPED, STATE_NOT_APPLICABLE)
                     else f'{name}:{state}')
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
