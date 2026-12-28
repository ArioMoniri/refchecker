"""Compatibility import path; the implementation is ``refchecker.core.reference_status``."""

from refchecker.core.reference_status import (  # noqa: F401
    FINAL_REFERENCE_STATUSES,
    NOT_CHECKED_REFERENCE_STATUSES,
    UNFINISHED_REFERENCE_STATUSES,
    classify_verification_result,
    sanitize_errors,
    split_errors_and_warnings,
)
