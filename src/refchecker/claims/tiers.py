"""Reference existence, shown as three tiers plus "could not check".

This is a view of the verification result the app already has. It makes no
lookup and no model call. ``effective_status`` mirrors
``getEffectiveReferenceStatus`` in ``web-ui/src/utils/referenceStatus.js``;
``tests/fixtures/citation_tiers.json`` runs against both.
"""

from __future__ import annotations

import re
from typing import Any, Dict, Iterable, List, Optional

from .labels import (TIER_CONSISTENT, TIER_COULD_NOT_CHECK, TIER_LABELS, TIER_MAJOR, TIER_MINOR, TIER_REASONS, TIERS)

_FINAL = ('error', 'warning', 'suggestion', 'unverified', 'verified', 'hallucination')
_RUNNING = ('in_progress', 'queued', 'processing', 'started')
#: Findings that say the lookup failed, not that the citation differs.
LOOKUP_FAILURES = ('api_failure', 'processing_failed', 'check_failed')

_TIER_BY_STATUS = {
    'verified': TIER_CONSISTENT,
    'suggestion': TIER_MINOR,
    'warning': TIER_MINOR,
    'error': TIER_MAJOR,
    'hallucination': TIER_MAJOR,
}


def _norm(value: Any) -> str:
    return re.sub(r'[^a-z0-9]+', ' ', str(value or '').lower()).strip()


def _found_authors(value: Any) -> List[str]:
    text = str(value or '').strip()
    if not text or text.upper() == 'NONE':
        return []
    return [part.strip() for part in text.split(';' if ';' in text else ',') if part.strip()]


def _author_matches(cited: Any, found: str) -> bool:
    cited_tokens, found_tokens = _norm(cited).split(), _norm(found).split()
    if not cited_tokens or not found_tokens or cited_tokens[-1] != found_tokens[-1]:
        return False
    cited_text, found_text = ' '.join(cited_tokens), ' '.join(found_tokens)
    if cited_text in found_text or found_text in cited_text:
        return True
    given = {token for token in found_tokens[:-1] if len(token) > 1}
    return any(token in given for token in cited_tokens[:-1] if len(token) > 1)


def llm_match(reference: Dict[str, Any]) -> bool:
    """The model flagged the reference, but what it found is the cited work."""
    assessment = reference.get('hallucination_assessment') or {}
    if assessment.get('verdict') != 'LIKELY' or not assessment.get('link'):
        return False
    if _norm(assessment.get('found_title')) != _norm(reference.get('title')):
        return False
    cited = [author for author in (reference.get('authors') or []) if author]
    found = _found_authors(assessment.get('found_authors'))
    if not cited or not found:
        return False
    matched = sum(1 for author in cited if any(_author_matches(author, other) for other in found))
    if matched < (len(cited) - 1 if len(cited) >= 3 else len(cited)):
        return False
    year = reference.get('year')
    return not year or str(year) in str(assessment.get('found_year') or '')


def _error_types(reference: Dict[str, Any]) -> List[str]:
    return [str((item or {}).get('error_type') or '').lower() for item in (reference.get('errors') or [])]


def effective_status(reference: Dict[str, Any], is_complete: bool = True) -> str:
    """The status whose icon the app shows for this reference."""
    base = str(reference.get('status') or '').strip().lower()
    assessment = reference.get('hallucination_assessment')
    matched = llm_match(reference)
    if reference.get('hallucination_check_pending') and not assessment:
        return 'checking'
    if base == 'unverified' and not assessment and not is_complete:
        return 'checking'
    if base == 'hallucination':
        return 'verified' if matched else 'hallucination'
    if matched:
        return 'suggestion' if reference.get('suggestions') else 'verified'
    types = _error_types(reference)
    if any(kind != 'unverified' and kind not in LOOKUP_FAILURES for kind in types):
        return 'error'
    if reference.get('warnings'):
        return 'warning'
    if any(kind in LOOKUP_FAILURES for kind in types):
        return 'unverified'
    if reference.get('suggestions'):
        return 'suggestion'
    if base in ('error', 'warning', 'suggestion'):
        return 'verified'
    if base in _FINAL:
        return base
    if base == 'pending' or base == 'checking' or base in _RUNNING:
        if is_complete:
            return 'unchecked'
        return 'pending' if base == 'pending' else 'checking'
    return 'verified'


def _incomplete(reference: Dict[str, Any], status: str) -> bool:
    """The stored row says there is a problem, or says nothing, and lists no finding.

    The icon shows such a row as verified, because the web app also empties the
    findings that the chosen citation style hides. Here the row is as stored,
    so nothing shows that the details match.
    """
    if status != 'verified' or llm_match(reference):
        return False
    return str(reference.get('status') or '').strip().lower() != 'verified'


def tier_for_status(status: str) -> str:
    """Tier of an effective status."""
    return _TIER_BY_STATUS.get(status, TIER_COULD_NOT_CHECK)


def _issue(item: Dict[str, Any], kind_key: str, detail_key: str, severity: str) -> Dict[str, Any]:
    return {
        'severity': severity,
        'field': item.get('error_type') or item.get(kind_key) or 'unspecified',
        'detail': item.get('error_details') or item.get(detail_key) or '',
        'cited': item.get('cited_value'),
        'found': item.get('actual_value'),
    }


def _issues(reference: Dict[str, Any]) -> List[Dict[str, Any]]:
    rows = [_issue(item, 'error_type', 'error_details', 'error') for item in reference.get('errors') or []
            if isinstance(item, dict)]
    rows += [_issue(item, 'warning_type', 'warning_details', 'warning') for item in reference.get('warnings') or []
             if isinstance(item, dict)]
    rows += [_issue(item, 'suggestion_type', 'suggestion_details', 'suggestion')
             for item in reference.get('suggestions') or [] if isinstance(item, dict)]
    return rows


def _could_not_check_reason(reference: Dict[str, Any], status: str) -> str:
    if status == 'verified':
        return 'incomplete_result'
    if status in ('pending', 'checking', 'unchecked'):
        return 'not_finished'
    if any(kind in LOOKUP_FAILURES for kind in _error_types(reference)):
        return 'source_failed'
    # The verifier names the sources that did not answer in the finding itself.
    details = ' '.join(str((item or {}).get('error_details') or '') for item in reference.get('errors') or [])
    if re.search(r'checker failures?:', details, re.I):
        return 'no_match_some_failed'
    return 'no_match'


def existence_row(reference: Dict[str, Any], is_complete: bool = True) -> Dict[str, Any]:
    """The existing verification result of one reference, as a tier."""
    status = effective_status(reference, is_complete)
    tier = TIER_COULD_NOT_CHECK if _incomplete(reference, status) else tier_for_status(status)
    reason = _could_not_check_reason(reference, status) if tier == TIER_COULD_NOT_CHECK else None
    assessment = reference.get('hallucination_assessment') or {}
    retraction = reference.get('retraction') if isinstance(reference.get('retraction'), dict) else None
    if tier == TIER_CONSISTENT:
        issues: List[Dict[str, Any]] = []
    else:
        issues = _issues(reference)
    return {
        'tier': tier,
        'tier_label': TIER_LABELS[tier],
        'status': status,
        'reason': reason,
        'reason_text': TIER_REASONS.get(reason) if reason else None,
        'issues': issues,
        'database': reference.get('matched_database'),
        'hallucination_note': assessment.get('explanation') if status == 'hallucination' else None,
        # None means "not checked", which is not the same as "not retracted".
        'retracted': bool(retraction.get('retracted')) if retraction and 'retracted' in retraction else None,
        'corrected': corrected_reference(reference) if tier in (TIER_MINOR, TIER_MAJOR) else None,
    }


_CORRECTION_KEYS = {
    'title': 'ref_title_correct', 'authors': 'ref_authors_correct', 'year': 'ref_year_correct',
    'venue': 'ref_venue_correct', 'doi': 'ref_doi_correct', 'url': 'ref_url_correct',
}


def corrected_reference(reference: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The correction the verifier already supplied, or None. Nothing is looked up."""
    fixes: Dict[str, Any] = {}
    for item in [*(reference.get('errors') or []), *(reference.get('warnings') or [])]:
        if not isinstance(item, dict):
            continue
        for field, key in _CORRECTION_KEYS.items():
            if item.get(key) not in (None, '', []):
                fixes[field] = item[key]
        kind = str(item.get('error_type') or item.get('warning_type') or '').lower()
        field = 'authors' if kind == 'author' else kind
        if field in _CORRECTION_KEYS and field not in fixes and item.get('actual_value') not in (None, '', []):
            fixes[field] = item['actual_value']
    stored = reference.get('corrected_reference')
    if isinstance(stored, dict):
        fixes.update({key: value for key, value in stored.items()
                      if key in _CORRECTION_KEYS and value not in (None, '', [])})
    if not fixes:
        return None
    merged = {field: reference.get(field) for field in ('title', 'authors', 'year', 'venue', 'doi')}
    merged['url'] = reference.get('cited_url') or reference.get('url')
    cited = citation_line(merged)
    merged.update(fixes)
    merged['cited_text'] = cited
    merged['changed'] = sorted(fixes)
    merged['text'] = citation_line(merged)
    return merged


def citation_line(fields: Dict[str, Any]) -> str:
    """One line of plain text from the fields that are present."""
    authors = fields.get('authors')
    if isinstance(authors, (list, tuple)):
        authors = ', '.join(str(author) for author in authors if author)
    doi = re.sub(r'^https?://(?:dx\.)?doi\.org/', '', str(fields.get('doi') or ''), flags=re.I)
    url = fields.get('url') or fields.get('cited_url')
    parts = [
        str(authors or ''),
        f"({fields['year']})" if fields.get('year') not in (None, '', 0) else '',
        str(fields.get('title') or ''),
        str(fields.get('venue') or ''),
        f'doi:{doi}' if doi else '',
        str(url or '') if not doi else '',
    ]
    return '. '.join(part.strip().rstrip('.') for part in parts if part and part.strip())


def tier_counts(rows: Iterable[Dict[str, Any]]) -> Dict[str, int]:
    counts = {tier: 0 for tier in TIERS}
    for row in rows:
        counts[row['tier']] += 1
    counts['total'] = sum(counts[tier] for tier in TIERS)
    return counts
