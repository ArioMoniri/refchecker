#!/usr/bin/env python3
"""
Shared representation of "no references could be extracted" for all paths.

An empty reference list must never look like a clean paper.  The CLI, the
bulk runner and the WebUI all describe the condition through this module so
the status string, the report record layout, the user-facing reason and the
process exit code stay identical across paths.
"""

from typing import Any, Dict, Optional

EXTRACTION_FAILED_STATUS = 'extraction_failed'
EXTRACTION_OK_STATUS = 'ok'

# Process exit codes, shared by every entry point:
#
#   0    every paper was processed and yielded references
#   1    usage, configuration or fatal start-up error
#   2    the run finished, some (not all) papers failed or yielded no references.
#        Only returned by runs with a research export (--research-export); other
#        bulk runs record partial failures per paper in the report and exit 0.
#   3    the run finished, but no paper yielded references (a single paper whose
#        references could not be extracted, or every paper of a bulk run failed)
#   4    stopped before the end by SIGTERM or --max-runtime; what was checked is
#        saved, and the same command continues a run over a list of papers
#   130  interrupted at once (Ctrl-C, or a second signal); outputs written so far are valid
EXIT_CODE_OK = 0
EXIT_CODE_ERROR = 1
EXIT_CODE_PARTIAL_FAILURE = 2
EXIT_CODE_EXTRACTION_FAILED = 3
EXIT_CODE_STOPPED = 4
EXIT_CODE_INTERRUPTED = 130

PAPER_STATUS_RECORD_TYPE = 'paper_status'


def describe_extraction_failure(
    reason: Optional[str] = None,
    extraction_method: Optional[str] = None,
    llm_available: bool = False,
) -> str:
    """Human-readable explanation used by every path for a zero-reference result."""
    details = (reason or '').strip()
    if not details:
        method = (extraction_method or '').lower()
        if method in ('pdf', 'text', 'file', ''):
            details = 'No references could be extracted from the document text.'
        else:
            details = f"No references could be extracted from the {extraction_method} bibliography."
    # The LLM / GROBID hint is about parsing document text; it cannot help a
    # structured identifier whose sources simply hold no reference list.
    structured = (extraction_method or '').lower() == 'structured source'
    if not llm_available and not structured and 'llm' not in details.lower():
        details = details.rstrip('.') + (
            '. Deterministic parsing found nothing usable; configure an LLM provider '
            '(--llm-provider) or GROBID for harder layouts.'
        )
    return details


def build_extraction_status(
    reference_count: int,
    reason: Optional[str] = None,
    extraction_method: Optional[str] = None,
    llm_available: bool = False,
) -> Dict[str, Any]:
    """Status block for API/WebUI payloads: ``{'extraction_status': ..., ...}``."""
    if reference_count > 0:
        return {'extraction_status': EXTRACTION_OK_STATUS, 'extraction_failure_reason': None}
    return {
        'extraction_status': EXTRACTION_FAILED_STATUS,
        'extraction_failure_reason': describe_extraction_failure(reason, extraction_method, llm_available),
    }


def build_extraction_failure_entry(
    source_paper_id: str = '',
    source_title: str = '',
    source_authors: str = '',
    source_year: Optional[int] = None,
    source_url: str = '',
    reason: Optional[str] = None,
    extraction_method: Optional[str] = None,
    llm_available: bool = False,
) -> Dict[str, Any]:
    """Report record for a paper whose references could not be extracted.

    The record uses the same columns as per-reference records (so it lands in
    json, jsonl and csv reports unchanged) with ``error_type='extraction_failed'``
    and empty reference fields.
    """
    return {
        'record_type': PAPER_STATUS_RECORD_TYPE,
        'paper_status': EXTRACTION_FAILED_STATUS,
        'source_paper_id': source_paper_id or '',
        'source_title': source_title or '',
        'source_authors': source_authors or '',
        'source_year': source_year,
        'source_url': source_url or '',
        'ref_paper_id': '',
        'ref_title': '',
        'ref_authors_cited': '',
        'ref_year_cited': None,
        'ref_url_cited': '',
        'ref_raw_text': '',
        'error_type': EXTRACTION_FAILED_STATUS,
        'error_details': describe_extraction_failure(reason, extraction_method, llm_available),
        'extraction_method': extraction_method or '',
        'ref_standard_format': None,
    }


def is_extraction_failure_record(record: Dict[str, Any]) -> bool:
    return bool(record) and record.get('record_type') == PAPER_STATUS_RECORD_TYPE \
        and record.get('paper_status') == EXTRACTION_FAILED_STATUS


def extraction_failure_exit_code(failed_papers: int, total_papers: int) -> int:
    """Exit code for a finished run.

    Non-zero when a single-paper run extracted nothing, or when every paper of
    a multi-paper run failed.  A bulk run with partial failures exits 0: the
    failures are recorded per paper in the report and the run continues.
    """
    return run_exit_code(failed_papers, total_papers, partial_failure_code=EXIT_CODE_OK)


def run_exit_code(failed_papers: int, total_papers: int, partial_failure_code: int = EXIT_CODE_OK) -> int:
    """The single exit-code rule for a finished run (see the table above).

    *partial_failure_code* is what "some but not all papers failed" maps to:
    ``EXIT_CODE_PARTIAL_FAILURE`` for research-export runs, ``EXIT_CODE_OK``
    otherwise.
    """
    if failed_papers <= 0:
        return EXIT_CODE_OK
    if failed_papers >= max(total_papers, 1):
        return EXIT_CODE_EXTRACTION_FAILED
    return partial_failure_code
