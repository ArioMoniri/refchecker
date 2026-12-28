"""Canonical verification-result classification for the web backend.

Turning the checker's raw `(verified_data, errors, url)` tuple into a status and
a sanitized issue list is subtle: the checker signals severity by *which key* it
sets (`error_type` / `warning_type` / `info_type`), and several categories get
reclassified after the fact (timeouts become "unverified", a URL error against a
non-academic link is dropped when the webpage checker already confirmed the
paper, and so on).

This lived inline in `ProgressRefChecker._format_verification_result`, which
meant the single-reference re-verify endpoint in `main.py` had its own
hand-rolled copy. That copy flattened `warning_type` into `error_type` and so
could never return `error` — re-verifying a reference with a genuine author
mismatch silently downgraded it to a warning, while the very same checker output
came back as an error through the normal batch flow.

Both callers now share the implementation below.
"""

import re
from typing import Any, Dict, List, Optional, Tuple

from refchecker.core.not_found_kind import NOTHING_SEARCHED_KINDS
from refchecker.utils.error_utils import MERGE_FIELDS, is_note


# The per-reference statuses. web-ui/src/utils/referenceStatus.js mirrors them.
# Anything outside these sets is "unknown" and never counts as verified.
FINAL_REFERENCE_STATUSES = frozenset(
    {"error", "warning", "suggestion", "unverified", "verified", "hallucination"})
UNFINISHED_REFERENCE_STATUSES = frozenset(
    {"pending", "checking", "in_progress", "queued", "processing", "started"})
# The run ended, or gave up on the reference, before there was a result.
NOT_CHECKED_REFERENCE_STATUSES = frozenset(
    {"unchecked", "not_checked", "cancelled", "canceled", "timeout", "timed_out", "skipped"})

#: Findings that say a lookup failed. The citation itself was not found to differ.
LOOKUP_FAILURES = frozenset({"api_failure", "processing_failed", "check_failed"})


_DID_NOT_ANSWER = re.compile(r"timed out|checker failures?:|all available checkers failed", re.I)


def lookup_incomplete(ref: Dict[str, Any]) -> bool:
    """True when a source failed before the reference was settled.

    Such a result says nothing about the work, so it is never reused for
    another check, and checking the reference again always asks the sources.
    """
    if any(isinstance(note, dict) and note.get("code") == "place_lookup_failed" for note in ref.get("reference_notes") or []):
        return True
    for issue in ref.get("errors") or []:
        if not isinstance(issue, dict):
            continue
        kind = str(issue.get("error_type") or "").lower()
        if kind in LOOKUP_FAILURES or kind == "timeout":
            return True
        if kind == "unverified" and _DID_NOT_ANSWER.search(str(issue.get("error_details") or "")):
            return True
    return False


def base_reference_status(ref: Dict[str, Any]) -> str:
    """The stored status in its current spelling, '' when there is none."""
    status = str(ref.get("status") or "").strip().lower()
    return "hallucination" if status == "hallucinated" else status


def is_citation_error(issue: Any) -> bool:
    """True for an entry of ``errors`` that says the citation is wrong."""
    if not isinstance(issue, dict):
        return False
    kind = str(issue.get("error_type") or "").lower()
    return kind != "unverified" and kind not in LOOKUP_FAILURES


def _words(value: Any) -> List[str]:
    return re.sub(r"[^a-z0-9]+", " ", str(value or "").lower()).split()


def _names(authors: Any) -> List[str]:
    if isinstance(authors, str):
        authors = [authors]
    names = [author.get("name") if isinstance(author, dict) else author for author in authors or []]
    return [str(name) for name in names if name]


def _found_names(value: Any) -> List[str]:
    text = str(value or "").strip()
    if not text or text.upper() == "NONE":
        return []
    return [part.strip() for part in text.split(";" if ";" in text else ",") if part.strip()]


def _same_author(cited: str, found: str) -> bool:
    cited_words, found_words = _words(cited), _words(found)
    if not cited_words or not found_words or cited_words[-1] != found_words[-1]:
        return False
    cited_text, found_text = " ".join(cited_words), " ".join(found_words)
    if cited_text in found_text or found_text in cited_text:
        return True
    given = {word for word in found_words[:-1] if len(word) > 1}
    return any(word in given for word in cited_words[:-1] if len(word) > 1)


def llm_found_the_cited_work(ref: Dict[str, Any]) -> bool:
    """The model flagged the reference, but the record it found is the cited work."""
    assessment = ref.get("hallucination_assessment")
    if not isinstance(assessment, dict) or assessment.get("verdict") != "LIKELY" or not assessment.get("link"):
        return False
    if _words(assessment.get("found_title")) != _words(ref.get("title")):
        return False
    cited, found = _names(ref.get("authors")), _found_names(assessment.get("found_authors"))
    if not cited or not found:
        return False
    matched = sum(1 for author in cited if any(_same_author(author, other) for other in found))
    if matched < (len(cited) - 1 if len(cited) >= 3 else len(cited)):
        return False
    year = ref.get("year")
    return not year or str(year) in str(assessment.get("found_year") or "")


def effective_reference_status(ref: Dict[str, Any], is_complete: bool = True) -> str:
    """The one status shown and counted for a stored reference, on every surface.

    Used by the history counters, the exported reports and the citation check.
    ``getEffectiveReferenceStatus`` in web-ui/src/utils/referenceStatus.js
    mirrors it, and tests/fixtures/reference_status_cases.json runs against
    both. 'unchecked' and 'unknown' mean "no result" and never count as a pass.
    """
    base = base_reference_status(ref)
    assessment = ref.get("hallucination_assessment")
    if ref.get("hallucination_check_pending") and not assessment:
        return "checking"
    if (base == "unverified" and not assessment and not is_complete
            and ref.get("unverified_kind") not in NOTHING_SEARCHED_KINDS):
        return "checking"
    matched = llm_found_the_cited_work(ref)
    if base == "hallucination":
        return "verified" if matched else "hallucination"
    if matched:
        return "suggestion" if ref.get("suggestions") else "verified"

    errors = ref.get("errors") or []
    if any(is_citation_error(issue) for issue in errors):
        return "error"
    if ref.get("warnings"):
        return "warning"
    if any(isinstance(issue, dict) and str(issue.get("error_type") or "").lower() in LOOKUP_FAILURES for issue in errors):
        return "unverified"
    if base in UNFINISHED_REFERENCE_STATUSES:
        return "unchecked" if is_complete else ("pending" if base == "pending" else "checking")
    if base in NOT_CHECKED_REFERENCE_STATUSES:
        return "unchecked"
    if base not in FINAL_REFERENCE_STATUSES:
        return "pending" if not base and not is_complete else "unknown"
    if ref.get("suggestions"):
        return "suggestion"
    # Flagged by the checker, but no issue is left.
    return "verified" if base in {"error", "warning", "suggestion"} else base


def sanitize_errors(errors: Optional[List[Dict[str, Any]]]) -> List[Dict[str, Any]]:
    """Normalize raw checker findings, preserving their original severity.

    The checker distinguishes severity by key (`error_type` vs `warning_type` vs
    `info_type`); collapsing them all onto `error_type` without recording where
    they came from is what made severity unrecoverable downstream, so the origin
    is kept as the `is_warning` / `is_suggestion` flags.
    """
    sanitized: List[Dict[str, Any]] = []
    for err in (errors or []):
        if is_note(err):
            # A remark on how the reference was read or matched, shown on its
            # own (refchecker.utils.error_utils.result_remarks).
            continue
        e_type = err.get('error_type') or err.get('warning_type') or err.get('info_type')
        details = err.get('error_details') or err.get('warning_details') or err.get('info_details')
        if not e_type and not details:
            continue
        is_info = 'info_type' in err
        is_warning = 'warning_type' in err
        # Backfill actual_value from the typed correction fields: "missing"
        # issues (year/venue/title/authors) populate ONLY ref_*_correct, not
        # actual_value, so the corrected-bibtex builder would otherwise drop
        # exactly the value the warning told the user to add.
        _actual = err.get('actual_value')
        if not _actual:
            _actual = (err.get('ref_year_correct') or err.get('ref_venue_correct')
                       or err.get('ref_title_correct') or err.get('ref_authors_correct')
                       or err.get('ref_doi_correct'))
        _san = {
            # Map 'timeout' to 'unverified' since timeouts mean we couldn't verify.
            "error_type": 'unverified' if e_type == 'timeout' else (e_type or 'unknown'),
            "error_details": details if e_type != 'timeout' else 'Verification timed out',
            "cited_value": err.get('cited_value'),
            "actual_value": _actual,
            "is_suggestion": is_info,
            "is_warning": is_warning,
        }
        # Carry the typed correction fields through so the FE corrected-bibtex
        # builder can recover year/venue/title/authors even when the checker
        # only set the typed field.
        for _k in ("ref_year_correct", "ref_venue_correct", "ref_title_correct",
                   "ref_authors_correct", "ref_doi_correct", "unverified_kind", "unverified_reason",
                   *MERGE_FIELDS):
            if err.get(_k):
                _san[_k] = err.get(_k)
        sanitized.append(_san)
    return sanitized


def _is_url_references_paper(entry: Dict[str, Any]) -> bool:
    """A 'url' finding the webpage checker resolved in the reference's favour."""
    return (
        entry.get('error_type') == 'url'
        and 'url references paper' in (entry.get('error_details') or '').lower()
    )


def classify_verification_result(
    reference: Dict[str, Any],
    verified_data: Optional[Dict[str, Any]],
    errors: Optional[List[Dict[str, Any]]],
    url: Optional[str],
) -> Tuple[str, List[Dict[str, Any]]]:
    """Return `(status, sanitized_errors)` for one verified reference.

    `status` is one of: error, warning, suggestion, verified, unverified.
    """
    sanitized = sanitize_errors(errors)

    has_errors = any(
        e.get('error_type') not in ['unverified']
        and not e.get('is_suggestion')
        and not e.get('is_warning')
        # 'url' errors where the URL references the paper are informational,
        # not real errors — the webpage checker confirmed the cited URL
        # contains the paper title.
        and not _is_url_references_paper(e)
        for e in sanitized
    )
    has_warnings = any(e.get('is_warning') and not e.get('is_suggestion') for e in sanitized)
    has_suggestions = any(e.get('is_suggestion') for e in sanitized)
    is_unverified = any(e.get('error_type') == 'unverified' for e in sanitized)
    url_references_paper = any(
        'url references paper' in (e.get('error_details') or '').lower()
        for e in (errors or [])
    )

    if is_unverified:
        from refchecker.checkers.web_search import is_academic_url

        cited_url = reference.get('cited_url') or reference.get('url') or url or ''
        real_errors = [
            e for e in sanitized
            if e.get('error_type') != 'unverified'
            and not e.get('is_suggestion')
            and not e.get('is_warning')
        ]
        cited_url_lower = cited_url.lower()
        is_direct_pdf = cited_url_lower.split('?', 1)[0].endswith('.pdf')
        if (
            real_errors
            and all(e.get('error_type') == 'url' for e in real_errors)
            and not is_academic_url(cited_url)
            and (not is_direct_pdf or 'openai.com' in cited_url_lower)
        ):
            sanitized = [e for e in sanitized if e.get('error_type') != 'url']
            has_errors = False

    if has_errors:
        status = 'error'
    elif has_warnings:
        status = 'warning'
    elif has_suggestions:
        status = 'suggestion'
    elif is_unverified and url_references_paper:
        # The cited URL was checked and confirmed to contain the paper —
        # treat as verified even though it wasn't found in academic databases.
        status = 'verified'
        # Strip the unverified + url-references-paper errors since they're
        # now resolved — the URL confirms the paper exists.
        sanitized = [
            e for e in sanitized
            if e.get('error_type') != 'unverified' and not _is_url_references_paper(e)
        ]
    elif is_unverified:
        status = 'unverified'
    else:
        status = 'verified'

    return status, sanitized


def split_errors_and_warnings(
    sanitized: List[Dict[str, Any]],
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Split a sanitized list into the `errors` / `warnings` fields of a row.

    Keeping warnings out of `errors` matters for display as well as counts: the
    status-icon precedence is hallucination > error > warning, so a warning left
    sitting in `errors` renders an error icon that contradicts the row's own
    status.
    """
    errors = [
        e for e in sanitized
        if e.get('error_type')
        and e.get('error_type') != 'unverified'
        and not e.get('is_warning')
        and not e.get('is_suggestion')
    ]
    warnings = [e for e in sanitized if e.get('is_warning') and not e.get('is_suggestion')]
    return errors, warnings
