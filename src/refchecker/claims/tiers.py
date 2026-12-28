"""Reference existence, shown as three tiers plus "could not check".

This is a view of the verification result the app already has. It makes no
lookup and no model call. The status comes from ``core/reference_status.py``;
``tests/fixtures/citation_tiers.json`` runs against this and the web UI.
"""

from __future__ import annotations

import re
from typing import Any, Dict, Iterable, List, Optional

from refchecker.core.reference_status import (LOOKUP_FAILURES, base_reference_status, effective_reference_status,
                                              llm_found_the_cited_work)

from .labels import (TIER_CONSISTENT, TIER_COULD_NOT_CHECK, TIER_LABELS, TIER_MAJOR, TIER_MINOR, TIER_REASONS, TIERS)

_TIER_BY_STATUS = {
    'verified': TIER_CONSISTENT,
    'suggestion': TIER_MINOR,
    'warning': TIER_MINOR,
    'error': TIER_MAJOR,
    'hallucination': TIER_MAJOR,
}


def _error_types(reference: Dict[str, Any]) -> List[str]:
    return [str((item or {}).get('error_type') or '').lower() for item in (reference.get('errors') or [])]


def _incomplete(reference: Dict[str, Any], status: str) -> bool:
    """The stored row says there is a problem, or says nothing, and lists no finding.

    The icon shows such a row as verified, because the web app also empties the
    findings that the chosen citation style hides. Here the row is as stored,
    so nothing shows that the details match.
    """
    if status != 'verified' or llm_found_the_cited_work(reference):
        return False
    return base_reference_status(reference) != 'verified'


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
    if status in ('verified', 'unknown'):
        return 'incomplete_result'
    if status in ('pending', 'checking', 'unchecked'):
        return 'not_finished'
    kind = reference.get('unverified_kind')
    if kind in ('not_a_public_work', 'unparsed_reference'):
        return kind
    if any(code in LOOKUP_FAILURES for code in _error_types(reference)):
        return 'source_failed'
    # The verifier names the sources that did not answer in the finding itself.
    details = ' '.join(str((item or {}).get('error_details') or '') for item in reference.get('errors') or [])
    if re.search(r'verification timed out', details, re.I):
        return 'source_failed'
    if re.search(r'checker failures?:', details, re.I):
        return 'no_match_some_failed'
    return 'no_match'


#: Outcomes of the notice check that a reader of a claim has to know (``refchecker.notices``).
NOTICE_LABELS = {'retracted': 'Retracted', 'withdrawn': 'Withdrawn', 'concern': 'Expression of concern'}


def existence_row(reference: Dict[str, Any], is_complete: bool = True) -> Dict[str, Any]:
    """The existing verification result of one reference, as a tier."""
    status = effective_reference_status(reference, is_complete)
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
        'retracted': (retraction or {}).get('retracted'),
        'notice': NOTICE_LABELS.get((retraction or {}).get('status')),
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
    original = reference.get('original_reference')
    if isinstance(original, dict) and 'doi' in original and not original['doi']:
        merged['doi'] = None                   # the matched record's DOI, which the paper does not print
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
