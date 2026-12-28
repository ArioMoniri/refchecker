"""Compatibility import path; the implementation is ``refchecker.core.reference_status``."""

from refchecker.core.reference_status import (  # noqa: F401
    FINAL_REFERENCE_STATUSES,
    NOT_CHECKED_REFERENCE_STATUSES,
    UNFINISHED_REFERENCE_STATUSES,
    base_reference_status,
    classify_verification_result,
    effective_reference_status,
    is_citation_error,
    llm_found_the_cited_work,
    lookup_incomplete,
    sanitize_errors,
    split_errors_and_warnings,
)
