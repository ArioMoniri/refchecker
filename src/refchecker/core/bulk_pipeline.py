"""Bulk paper review pipeline.

Keeps multi-paper scheduling, batching, progress reporting, and aggregation
out of the single-paper CLI path.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeoutError, as_completed
from dataclasses import asdict, dataclass, field
from queue import Empty, Queue
from typing import TYPE_CHECKING, Any, Callable, Dict, List, Optional, Sequence

from refchecker.core.ai_checks import report_lines, run_for_paper
from refchecker.core.reference_journal import PaperJournal, ReferenceJournal, settings_key
from refchecker.core.run_control import REASON_CANCELLED, REASON_TEXT, STOP_GRACE_SECONDS, RunStopped
from refchecker.core.run_progress import RunProgress
from refchecker.core.hallucination_policy import (
    apply_hallucination_verdict,
    build_hallucination_error_entry,
    pre_screen_hallucination,
    run_hallucination_check,
    should_defer_likely_to_llm,
)
from refchecker.utils.arxiv_utils import get_bibtex_content
from refchecker.utils.bibtex_parser import detect_bibtex_format
from refchecker.utils.bbl_parser import is_compiled_latex_bibliography
from refchecker.utils.error_utils import is_note
from refchecker.utils.repeated_references import KEY as REPEATS_KEY, mark_repeated_references, with_repeat_note
from refchecker.utils.extraction_status import describe_extraction_failure, is_extraction_failure_record
from refchecker.utils.text_files import read_text_file
from refchecker.utils.text_utils import (
    detect_latex_bibliography_format,
    display_reference_value,
    extract_latex_references,
    validate_parsed_references,
)

logger = logging.getLogger(__name__)
_PRINT_LOCK = threading.RLock()
#: Papers checked at the same time. More would only queue at the rate limits of the sources.
PAPER_WORKERS = 6

if TYPE_CHECKING:
    from refchecker.core.refchecker import ArxivReferenceChecker


def _safe_print(*args, **kwargs) -> None:
    """Print that falls back to ascii+replace when stdout can't handle Unicode."""
    import sys
    with _PRINT_LOCK:
        try:
            print(*args, **kwargs, flush=True)
        except UnicodeEncodeError:
            text = ' '.join(str(a) for a in args)
            sys.stdout.buffer.write(text.encode('utf-8', errors='replace'))
            sys.stdout.buffer.write(b'\n')
            sys.stdout.buffer.flush()


def _print_progress(text: str) -> None:
    """A line about the run itself: on stderr, results are on stdout."""
    import sys
    with _PRINT_LOCK:
        try:
            print(text, file=sys.stderr, flush=True)
        except UnicodeEncodeError:
            print(text.encode('ascii', 'replace').decode(), file=sys.stderr, flush=True)


def _safe_print_labeled(emoji: str, text: str) -> None:
    """Print a multi-line error/warning with an emoji label, Unicode-safe.

    Mirrors print_labeled_multiline from error_utils but uses _safe_print
    so bulk output never crashes on Windows cp1252 consoles.
    """
    prefix = f'      {emoji} '
    lines = (text or '').splitlines() or ['']
    _safe_print(prefix + lines[0])
    indent = ' ' * 15
    for line in lines[1:]:
        _safe_print(indent + line)


def _normalize_cache_key(reference: Dict[str, Any]) -> Optional[tuple]:
    """Build a normalized cache key from a reference dict.

    Returns (title_lower, first_author_last_lower, year_str) or None if
    the reference doesn't have enough information to cache reliably.
    """
    title = (reference.get('title') or '').strip().lower()
    if not title or len(title) < 15:
        return None

    # Normalize: collapse whitespace, strip punctuation at edges
    title = re.sub(r'\s+', ' ', title).strip(' .,;:')

    authors = reference.get('authors') or []
    first_author_last = ''
    if authors and isinstance(authors, list) and authors[0]:
        # Take last token of first author as surname proxy
        parts = str(authors[0]).strip().split()
        if parts:
            first_author_last = parts[-1].lower().strip(' .,;:')

    year = str(reference.get('year') or '').strip()

    return (title, first_author_last, year)


def _cited_fingerprint(reference: Dict[str, Any]) -> tuple:
    """The cited fields a verdict is about, as the checker reads them.

    Authors count by surname and first initial, as in the author comparison:
    'A. Roe' and 'Ann Roe' are one citation, 'Bob Roe' and 'Doe A' are others.
    """
    from refchecker.utils.reference_fixups import fixup_reference_fields
    cited = dict(reference)
    fixup_reference_fields(cited)

    def letters(value: Any) -> str:
        return re.sub(r'[\W_]+', '', str(value or '').casefold())

    def person(name: str) -> tuple:
        words = re.sub(r'\.', ' ', name).split()
        if ',' in name:
            surname, given = name.split(',', 1)
        elif len(words) > 1 and re.fullmatch(r'[A-Z]{1,3}', words[-1]) and not re.fullmatch(r'[A-Z]{1,3}', words[0]):
            surname, given = ' '.join(words[:-1]), words[-1]     # 'Roe JA'
        else:
            surname, given = (words or [''])[-1], ' '.join(words[:-1])
        return letters(surname), letters(given)[:1]

    authors = cited.get('authors') or []
    names = [str(name.get('name') if isinstance(name, dict) else name or '') for name in (authors if isinstance(authors, list) else [authors])]
    return (letters(cited.get('title')), tuple(map(person, names)), str(cited.get('year') or ''), letters(cited.get('venue') or cited.get('journal')),
            *(str(cited.get(key) or '').strip().rstrip('/').casefold() for key in ('doi', 'url', 'cited_url')))


class BulkVerificationCache:
    """Thread-safe cross-paper cache for reference verification results.

    Keyed on normalized (title, first_author_last, year).  Stores the full
    (errors, url, verified_data) tuple so subsequent papers citing the same
    reference skip the API calls entirely. A citation that differs in another
    field (venue, DOI, authors) is compared on its own.
    """

    def __init__(self) -> None:
        self._cache: Dict[tuple, Any] = {}
        # Which sources were asked when the result was produced, stored with
        # it so a paper that reuses the result reports the same trace no
        # matter which paper finishes first.
        self._traces: Dict[tuple, Dict[str, Any]] = {}
        self._lock = threading.Lock()
        self.hits = 0
        self.misses = 0

    def get(self, reference: Dict[str, Any]) -> Optional[Any]:
        key = _normalize_cache_key(reference)
        if key is None:
            return None
        entry = (key, _cited_fingerprint(reference))
        with self._lock:
            if entry in self._cache:
                self.hits += 1
                trace = self._traces.get(entry)
                if trace and not reference.get('_source_trace'):
                    reference['_source_trace'] = trace
                return self._cache[entry]
            self.misses += 1
            return None

    def put(self, reference: Dict[str, Any], result: Any) -> None:
        key = _normalize_cache_key(reference)
        if key is None or self._depends_on_citation_text(reference, result):
            return
        entry = (key, _cited_fingerprint(reference))
        with self._lock:
            self._cache[entry] = result
            trace = reference.get('_source_trace')
            if trace:
                self._traces[entry] = trace

    def update(self, other: 'BulkVerificationCache') -> None:
        """Take over the results of *other*, which are newer."""
        with self._lock:
            self._cache.update(other._cache)
            self._traces.update(other._traces)

    def holds(self, reference: Dict[str, Any]) -> bool:
        """True when :meth:`get` would answer. Not counted as a lookup."""
        key = _normalize_cache_key(reference)
        return key is not None and (key, _cited_fingerprint(reference)) in self._cache

    @staticmethod
    def _depends_on_citation_text(reference: Dict[str, Any], result: Any) -> bool:
        """True when the result was read from this citation string, not only its fields.

        A title read from the DOI record, a match by journal and page and the
        kind of a "not found" do not hold for another citation that has the
        same title, author and year.
        """
        if reference.get('title_repaired_from_doi'):
            return True
        errors = result[0] if isinstance(result, tuple) and result else None
        return any(is_note(error) or error.get('unverified_kind') or error.get('warning_type') == 'possible_deposit_merge'
                   for error in errors or [] if isinstance(error, dict))

    @property
    def size(self) -> int:
        with self._lock:
            return len(self._cache)

    def stats_line(self) -> str:
        with self._lock:
            total = self.hits + self.misses
            pct = f'{self.hits / total * 100:.0f}%' if total else '0%'
            return f'cache: {self.size} entries, {self.hits} hits / {total} lookups ({pct})'


@dataclass
class BulkPaperJob:
    index: int
    input_spec: str
    #: ``time.monotonic()`` before which a paper that a source refused is not asked for again; 0 on the first try.
    not_before: float = 0.0


@dataclass
class BulkPaperResult:
    index: int
    input_spec: str
    paper_id: str
    title: str
    source_url: str
    elapsed_seconds: float
    references_processed: int
    total_errors_found: int
    total_warnings_found: int
    total_info_found: int
    total_unverified_refs: int
    total_arxiv_refs: int
    total_non_arxiv_refs: int
    total_other_refs: int
    papers_with_errors: int
    papers_with_warnings: int
    papers_with_info: int
    errors: List[Dict[str, Any]] = field(default_factory=list)
    fatal_error: bool = False
    fatal_error_message: Optional[str] = None
    used_regex_extraction: bool = False
    used_unreliable_extraction: bool = False
    extraction_problems: List[str] = field(default_factory=list)
    #: Entries that repeat a work listed earlier: {'number', 'repeats', 'title'}
    repeated_references: List[Dict[str, Any]] = field(default_factory=list)
    #: ``ai_detection`` and ``watermark`` with the paper they belong to, when those checks ran
    ai_checks: Optional[Dict[str, Any]] = None
    #: Which supplied reference list was checked (``ReferenceList.key``), '' for none.
    supplied_list: str = ''


def _supplied_list(research_run: Any, spec: str) -> Any:
    return (getattr(research_run, 'supplied_lists', None) or {}).get(spec)


def _supplied_list_key(research_run: Any, spec: str) -> str:
    supplied = _supplied_list(research_run, spec)
    return supplied.key() if supplied is not None else ''


def _get_checkpoint_path(report_file: Optional[str]) -> Optional[str]:
    """Return the checkpoint file path derived from the report file."""
    if not report_file or report_file == '-':
        return None
    base, _ = os.path.splitext(report_file)
    return base + '.checkpoint.jsonl'


def _get_partial_path(checkpoint_path: Optional[str]) -> Optional[str]:
    """Where the results of single references are kept until the run is complete."""
    return re.sub(r'\.checkpoint\.jsonl$', '', checkpoint_path) + '.partial.jsonl' if checkpoint_path else None


def _save_checkpoint(checkpoint_path: str, result: BulkPaperResult) -> None:
    """Append a completed result to the checkpoint file (JSONL)."""
    with open(checkpoint_path, 'a', encoding='utf-8') as f:
        f.write(json.dumps(asdict(result), ensure_ascii=False) + '\n')


def _rewrite_checkpoint(checkpoint_path: str, result_map: Dict[int, BulkPaperResult]) -> None:
    """Leave only the entries in use, without a line cut off by a kill."""
    temporary = checkpoint_path + '.tmp'
    with open(temporary, 'w', encoding='utf-8') as handle:
        for index in sorted(result_map):
            handle.write(json.dumps(asdict(result_map[index]), ensure_ascii=False, default=str) + '\n')
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, checkpoint_path)


def _load_checkpoint(
    checkpoint_path: str, input_specs: Sequence[str]
) -> Dict[int, BulkPaperResult]:
    """Load previously completed results from a checkpoint file.

    Only returns results whose input_spec matches the current run's
    input_specs at the same index, so stale checkpoints are ignored.
    """
    result_map: Dict[int, BulkPaperResult] = {}
    if not checkpoint_path or not os.path.exists(checkpoint_path):
        return result_map
    skipped = 0
    with open(checkpoint_path, 'r', encoding='utf-8', errors='replace') as f:
        for line_num, line in enumerate(f, 1):
            line = line.strip()
            if not line:
                continue
            try:
                data = json.loads(line)
                idx = data['index']
                # Validate: same spec at same index
                if idx < len(input_specs) and data.get('input_spec') == input_specs[idx]:
                    result_map[idx] = BulkPaperResult(**data)
            except (json.JSONDecodeError, KeyError, TypeError) as exc:
                skipped += 1
                logger.warning('Skipping corrupt checkpoint entry at line %d: %s', line_num, exc)
    if skipped:
        logger.warning('Loaded %d entries from checkpoint, skipped %d corrupt entries', len(result_map), skipped)
    return result_map


class BulkLLMExtractionBatcher:
    """LLM extraction for bulk runs: one reference list per request, as in the CLI and WebUI.

    Several papers used to share one request with a prompt of its own. Its
    answer skipped the parsing, chunking and repair of the shared extractor, so
    the same paper could give other references than in a single check.
    """

    def __init__(self, enabled: bool = True):
        self.enabled = enabled

    def extract_references(self, checker: Any, bibliography_text: str) -> List[Dict[str, Any]]:
        if not checker.llm_extractor:
            return []
        return checker.extract_references_with_llm(bibliography_text)

    def close(self) -> None:
        """Nothing to shut down."""


class AsyncHallucinationPool:
    """Thread-pool based hallucination assessment for non-blocking operation.

    This pool runs
    hallucination LLM calls concurrently via a ThreadPoolExecutor and returns
    futures that can be collected later — allowing paper workers to proceed
    to the next paper without waiting for hallucination results.
    """

    def __init__(self, max_workers: int = 4):
        self._executor = ThreadPoolExecutor(
            max_workers=max_workers,
            thread_name_prefix='HallucinationLLM',
        )

    def submit(self, error_entry: Dict[str, Any], llm_verifier: Any) -> Any:
        """Submit a hallucination check.  Returns a concurrent.futures.Future."""
        return self._executor.submit(
            run_hallucination_check,
            error_entry,
            llm_client=llm_verifier,
        )

    def shutdown(self, wait: bool = True) -> None:
        self._executor.shutdown(wait=wait)


def _print_bulk_reference_block(error_entry: Dict[str, Any], ref_idx: int, total_refs: int) -> None:
    """Print a single reference with errors in bulk mode, matching single-paper CLI format.

    ref_idx: 1-based index among error references for this paper.
    total_refs: total references in the paper (for context).
    """
    with _PRINT_LOCK:
        _print_bulk_reference_block_unlocked(error_entry, ref_idx, total_refs)


def _print_bulk_reference_block_unlocked(error_entry: Dict[str, Any], ref_idx: int, total_refs: int) -> None:
    """Print a bulk reference block while the caller holds _PRINT_LOCK."""
    if is_extraction_failure_record(error_entry):
        details = error_entry.get('error_details', '') or ''
        if not details.lower().startswith('reference extraction failed'):
            details = f'Reference extraction failed: {details}'
        _safe_print_labeled('❌', details)
        return
    ref_title = error_entry.get('ref_title', 'Untitled')
    ref_authors = error_entry.get('ref_authors_cited', '')
    ref_year = display_reference_value(error_entry.get('ref_year_cited', ''))
    ref_url = error_entry.get('ref_url_cited', '')
    ref_venue = display_reference_value(error_entry.get('ref_venue_cited', ''))
    ref_verified_url = error_entry.get('ref_verified_url', '')

    # Reference header with simple [n] index
    _safe_print(f'   [{ref_idx}] {ref_title}')
    if ref_authors:
        _safe_print(f'       {ref_authors}')
    if ref_venue:
        _safe_print(f'       {ref_venue}')
    if ref_year:
        _safe_print(f'       {ref_year}')
    if ref_url:
        _safe_print(f'       {ref_url}')

    _safe_print('')
    ref_matched_database = error_entry.get('matched_database', '')
    if ref_matched_database:
        _safe_print(f'       Matched Database: {ref_matched_database}')
    if ref_verified_url:
        _safe_print(f'       Verified URL: {ref_verified_url}')

    # Use original per-error dicts when available (preserves error/warning/info type)
    from refchecker.core.not_found_kind import KIND_NOT_INDEXED, unverified_kind
    original_errors = error_entry.get('_original_errors')
    if original_errors:
        has_unverified = any(
            e.get('error_type') == 'unverified'
            or e.get('warning_type') == 'unverified'
            or e.get('info_type') == 'unverified'
            for e in original_errors
        )
        kind, reason = unverified_kind(original_errors)
        if has_unverified and kind and kind != KIND_NOT_INDEXED:
            _safe_print(f'      ❓ {reason}')
        elif has_unverified:
            _safe_print(f'      ❓ Could not verify: {ref_title}')
            if reason:
                _safe_print(f'         {reason}')
            unverified_errs = [
                e for e in original_errors
                if e.get('error_type') == 'unverified'
                   or e.get('warning_type') == 'unverified'
                   or e.get('info_type') == 'unverified'
            ]
            if unverified_errs:
                detail = (unverified_errs[0].get('error_details')
                          or unverified_errs[0].get('warning_details')
                          or unverified_errs[0].get('info_details', ''))
                if detail:
                    _safe_print(f'         Subreason: {detail}')

        from refchecker.utils.error_utils import sort_issues_for_cli_display

        for error in sort_issues_for_cli_display(original_errors):
            error_details = (error.get('error_details')
                             or error.get('warning_details')
                             or error.get('info_details', 'Unknown error'))
            if 'warning_type' in error:
                _safe_print_labeled('⚠️ ', error_details)
            elif 'error_type' in error:
                _safe_print_labeled('❌', error_details)
            else:
                _safe_print_labeled('ℹ️ ', error_details)
        for note in error_entry.get('notes') or []:
            _safe_print_labeled('ℹ️ ', f'Note: {note}')
    else:
        # Fallback for entries without original errors (legacy / single-error)
        error_type = error_entry.get('error_type', '')
        error_details = error_entry.get('error_details', '')
        if error_type == 'unverified':
            _safe_print(f'      ❓ Could not verify: {ref_title}')
            if error_details:
                _safe_print(f'         Subreason: {error_details}')
        elif error_details:
            _safe_print_labeled('❌', error_details)

    # Hallucination flag (only shown for LIKELY)
    assessment = error_entry.get('hallucination_assessment', {})
    if assessment.get('verdict') == 'LIKELY':
        explanation = assessment.get('explanation', '')
        _safe_print(f'      🚩 Likely hallucinated: {explanation}')


class BulkProgressReporter:
    def __init__(self, total_papers: int, progress_only: bool = False):
        self.total_papers = total_papers
        self.progress_only = progress_only
        self.completed_papers = 0
        self.total_references = 0
        self.total_errors = 0
        self.total_warnings = 0
        self.total_info = 0
        self.total_unverified = 0
        self._lock = threading.Lock()

    def report(self, result: BulkPaperResult) -> None:
        with self._lock:
            self.completed_papers += 1
            self.total_references += result.references_processed
            self.total_errors += result.total_errors_found
            self.total_warnings += result.total_warnings_found
            self.total_info += result.total_info_found
            self.total_unverified += result.total_unverified_refs

            # Paper ID is 1-based start order (result.index is 0-based)
            paper_id = result.index + 1

            if self.progress_only:
                name = result.input_spec or result.paper_id or result.title
                outcome = f'{result.references_processed} references'
                if result.fatal_error:
                    outcome = f'failed: {result.fatal_error_message or "no references could be read"}'
                _print_progress(f'[{paper_id}/{self.total_papers}] {name}: {outcome} ({result.elapsed_seconds:.0f}s)')
                return

            with _PRINT_LOCK:
                # ── Paper header ──
                display_title = result.input_spec or result.paper_id or result.title
                _safe_print(f'\n📄 {dt.datetime.now().strftime("%H:%M:%S")} [{paper_id}/{self.total_papers}] {display_title}')
                if result.source_url and result.source_url != display_title:
                    _safe_print(f'   {result.source_url}')

                # ── Paper stats ──
                flagged_entries = [
                    e for e in result.errors
                    if e.get('hallucination_assessment', {}).get('verdict') == 'LIKELY'
                ]
                flagged_count = len(flagged_entries)
                paper_unverified = max(result.total_unverified_refs, flagged_count)
                elapsed = f'{result.elapsed_seconds:.0f}s'
                flag_note = f' hallucinated={flagged_count}' if flagged_count else ''
                _safe_print(
                    f'   refs={result.references_processed} '
                    f'errors={result.total_errors_found} warnings={result.total_warnings_found} '
                    f'info={result.total_info_found} unverified={paper_unverified}'
                    f'{flag_note} '
                    f'({elapsed})'
                )
                for problem in result.extraction_problems:
                    _safe_print(f'   ⚠️  Reference extraction: {problem}')

                for entry in result.repeated_references:
                    _safe_print_labeled('ℹ️ ', f"Reference {entry['number']} lists the same work as reference {entry['repeats']}: {entry['title']}")

                # ── Show all references with errors/warnings ──
                for ref_idx, error_entry in enumerate(result.errors, 1):
                    _safe_print('')
                    _print_bulk_reference_block(error_entry, ref_idx, result.references_processed)

                if getattr(result, 'ai_checks', None):
                    for line in report_lines(result.ai_checks):
                        _safe_print(f'   {line}' if line else '')
                    _safe_print('')

                # ── Running totals ──
                _safe_print(
                    f'   Totals: refs={self.total_references} '
                    f'errors={self.total_errors} warnings={self.total_warnings} '
                    f'info={self.total_info} unverified={self.total_unverified}'
                )


@dataclass
class _BulkCheckerConfig:
    checker_cls: type
    semantic_scholar_api_key: Optional[str]
    db_path: Optional[str]
    llm_config: Optional[Dict[str, Any]]
    debug_mode: bool
    enable_parallel: bool
    max_workers: int
    report_format: str
    cache_dir: Optional[str]
    extra_sources: tuple = ()
    db_paths: Optional[Dict[str, str]] = None

    @classmethod
    def from_checker(cls, checker: Any) -> '_BulkCheckerConfig':
        return cls(
            checker_cls=checker.__class__,
            semantic_scholar_api_key=getattr(checker, 'semantic_scholar_api_key', None),
            db_path=getattr(checker, 'db_path', None),
            llm_config=getattr(checker, 'llm_config_override', None),
            debug_mode=getattr(checker, 'debug_mode', False),
            enable_parallel=getattr(checker, 'enable_parallel', True),
            max_workers=getattr(checker, 'max_workers', 4),
            report_format=getattr(checker, 'report_format', 'json'),
            cache_dir=getattr(checker, 'cache_dir', None),
            extra_sources=tuple(getattr(checker, 'extra_sources', None) or ()),
            db_paths=dict(getattr(checker, 'db_paths', None) or {}),
        )

    def create_worker_checker(self) -> Any:
        worker = self._new_checker()
        if self.extra_sources:
            worker.set_extra_sources(self.extra_sources)
        return worker

    def _new_checker(self) -> Any:
        others = {name: path for name, path in (self.db_paths or {}).items() if name != 's2'}
        return self.checker_cls(
            **({'db_paths': self.db_paths} if others else {}),
            semantic_scholar_api_key=self.semantic_scholar_api_key,
            db_path=self.db_path,
            output_file=None,
            llm_config=self.llm_config,
            debug_mode=self.debug_mode,
            enable_parallel=self.enable_parallel,
            max_workers=self.max_workers,
            report_file=None,
            report_format=self.report_format,
            cache_dir=self.cache_dir,
        )


@dataclass
class _RunState:
    """What the workers of one run share, besides the caches."""

    progress: RunProgress
    stop_requested: Callable[[], bool]
    journal: Optional[ReferenceJournal] = None
    #: --progress-only: say nothing about what was found.
    progress_only: bool = False


def _begin_paper(checker: Any, spec: str, bibliography: List[Dict[str, Any]]) -> None:
    """Take up a paper whose reference list was read: results of an earlier session are put back."""
    state = getattr(checker, '_run_state', None)
    if state is None:
        return
    if state.stop_requested():
        raise RunStopped
    checker._paper_spec = spec
    if state.journal is not None:
        checker._paper_journal = PaperJournal(state.journal, spec, bibliography)
    state.progress.open_paper(spec, len(bibliography), len(_stored_results(checker)))


def _stored_results(checker: Any) -> Dict[int, tuple]:
    journal = getattr(checker, '_paper_journal', None)
    return journal.results if journal is not None else {}


def _still_to_check(checker: Any, references: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    stored = _stored_results(checker)
    return [reference for reference in references if id(reference) not in stored]


def _count_checked(checker: Any, count: int, looked_up: bool) -> None:
    state = getattr(checker, '_run_state', None)
    if state is not None:
        state.progress.add(getattr(checker, '_paper_spec', ''), count, looked_up)


class _Heartbeat:
    """Keeps the progress figures moving while papers are being checked."""

    def __init__(self, research_run: Any) -> None:
        self._run, self._stop = research_run, threading.Event()
        self._thread = threading.Thread(target=self._beat, name='RunHeartbeat', daemon=True)

    def _beat(self) -> None:
        while not self._stop.wait(0.5):
            self._run.heartbeat()

    def __enter__(self) -> '_Heartbeat':
        if self._run is not None:
            self._thread.start()
        return self

    def __exit__(self, *_exc: Any) -> None:
        self._stop.set()
        if self._run is not None:
            self._thread.join(timeout=5)


def _record_bulk_crash(exc: BaseException, stage: str) -> None:
    """Save a local crash report for an unexpected per-paper exception.

    The exception is still handled exactly as before (the paper is recorded as
    failed); this only leaves a redacted report behind (shared
    ``refchecker.utils.crash_report``). The paper itself is never recorded.
    """
    try:
        from refchecker.utils.crash_report import record_crash
        record_crash(exc, source='bulk', context={'stage': stage})
    except Exception:  # noqa: BLE001 - reporting must never affect the run
        pass


#: Least pause before a paper whose reference list was refused is asked for again.
ASK_AGAIN_SECONDS = 60.0
#: Papers named at the end of a run; all are in the papers table.
NAMED_PAPERS = 20
#: Share of references without a lookup above which the summary warns.
NOT_CHECKED_WARNING_SHARE = 0.03


def _refused_for_now(reason: Optional[str]) -> bool:
    """True when no source could be asked for the reference list (rate limit, outage)."""
    from refchecker.core.research_export import is_transient_failure
    return is_transient_failure(reason)


def wait_until(moment: float, stop_requested: Callable[[], bool]) -> bool:
    """Wait until ``time.monotonic()`` reaches *moment*. False when a stop was asked for meanwhile."""
    while time.monotonic() < moment:
        if stop_requested():
            return False
        time.sleep(min(0.5, max(0.0, moment - time.monotonic())))
    return True


def _print_gaps(results: Sequence[BulkPaperResult], overall: Optional[Dict[str, Any]] = None) -> None:
    """Say what the run could not look at, so that it does not pass for complete."""
    refused = [result for result in results if result.fatal_error and _refused_for_now(result.fatal_error_message)]
    if refused:
        limited = sum((result.fatal_error_message or '').startswith('rate_limited:') for result in refused)
        named = ', '.join(result.input_spec for result in refused[:NAMED_PAPERS])
        more = f' and {len(refused) - NAMED_PAPERS} more' if len(refused) > NAMED_PAPERS else ''
        _safe_print(f'⚠️  The reference lists of {len(refused)} paper(s) could not be fetched (rate limit: {limited}, '
                    f'source unavailable: {len(refused) - limited}). They may well have one: {named}{more}')
        _safe_print('   To try them again, run the same command with --retry-failed transient')
    total, unchecked = int((overall or {}).get('references_all') or 0), int((overall or {}).get('not_checked') or 0)
    if unchecked:
        mark = '⚠️ ' if unchecked / max(total, 1) >= NOT_CHECKED_WARNING_SHARE else 'ℹ️ '
        _safe_print(f'{mark} {unchecked} of {total} references ({unchecked / max(total, 1):.1%}) were never looked up, mostly '
                    'because no title could be read (outcome not_checked). They say nothing about whether the work exists.')


def run_bulk_paper_check(root_checker: Any, input_specs: Sequence[str], debug_mode: bool = False) -> None:
    # Deduplicate while preserving order
    seen: set[str] = set()
    unique_specs: list[str] = []
    for spec in input_specs:
        normalised = spec.strip()
        if normalised not in seen:
            seen.add(normalised)
            unique_specs.append(normalised)
    dropped = len(input_specs) - len(unique_specs)
    input_specs = unique_specs

    config = _BulkCheckerConfig.from_checker(root_checker)
    research_run = getattr(root_checker, 'research_run', None)
    claim_check = getattr(root_checker, 'claim_check', None)
    ai_checks = getattr(root_checker, 'ai_checks', None)
    progress_only = bool(getattr(research_run, 'progress_only', False))
    announce = _print_progress if progress_only else _safe_print

    # Suppress INFO and WARNING logging in bulk mode to keep output clean.
    # Only errors and paper-level progress lines are printed. A run embedded
    # in a server (the web UI) shares the process, so its logging is left alone.
    if not debug_mode and not getattr(research_run, 'embedded', False):
        logging.getLogger().setLevel(logging.ERROR)

    announce(f'\nBulk check: {len(input_specs)} papers queued' + (f' ({dropped} duplicate(s) removed)' if dropped else ''))

    # --- Resume support: load checkpoint if available ---
    checkpoint_path = _get_checkpoint_path(getattr(root_checker, 'report_file', None))
    if research_run is not None and research_run.export is not None:
        # The research export owns its resume state so the per-reference
        # files and the checkpoint can never disagree.
        checkpoint_path = research_run.checkpoint_path
    result_map: Dict[int, BulkPaperResult] = {}
    if checkpoint_path:
        result_map = _load_checkpoint(checkpoint_path, input_specs)
        if ai_checks is not None:
            # A paper checked before these options were given is checked again.
            result_map = {index: result for index, result in result_map.items() if result.ai_checks or result.fatal_error}
        edited = [index for index, previous in result_map.items()
                  if previous.supplied_list != _supplied_list_key(research_run, previous.input_spec)]
        for index in edited:
            del result_map[index]
        if edited:
            announce(f'♻️  The reference lists of {len(edited)} completed paper(s) changed: they are checked again')
        if research_run is not None and research_run.retry_failed:
            from refchecker.core.research_export import is_transient_failure
            transient_only = research_run.retry_failed == 'transient'
            failed = [index for index, previous in result_map.items() if previous.fatal_error]
            retried = [index for index in failed
                       if not transient_only or is_transient_failure(result_map[index].fatal_error_message)]
            for index in retried:
                del result_map[index]
            if retried or failed:
                kept = len(failed) - len(retried)
                announce(f'🔁 Retrying {len(retried)} previously failed paper(s) (--retry-failed '
                            f'{research_run.retry_failed})'
                            + (f'; {kept} with a non-transient reason kept as they are' if kept else ''))
        if research_run is not None and research_run.export is not None:
            research_run.export.reconcile(previous.input_spec for previous in result_map.values())
        if os.path.exists(checkpoint_path):
            # Stale entries (retried, or from a different list) and a cut-off line go.
            _rewrite_checkpoint(checkpoint_path, result_map)
        if result_map:
            announce(f'♻️  Resuming: {len(result_map)}/{len(input_specs)} papers already completed (checkpoint: {os.path.basename(checkpoint_path)})')

    verification_cache = BulkVerificationCache()
    journal: Optional[ReferenceJournal] = None
    if checkpoint_path:
        journal = ReferenceJournal(_get_partial_path(checkpoint_path), settings_key(root_checker, research_run))

        def reuse_in_other_papers(reference: Dict[str, Any], result: tuple) -> None:
            verification_cache.put(reference, result)
            if research_run is not None:
                research_run.remember_trace(_normalize_cache_key(reference), reference.get('_source_trace'))

        journal.start([result.input_spec for result in result_map.values()], reuse_in_other_papers)
        wanted = set(input_specs)
        journal.unfinished = {spec: saved for spec, saved in journal.unfinished.items() if spec in wanted}
        stored = sum(done for done, _total in journal.counts().values())
        if stored:
            announce(f'♻️  Resuming: {stored} references of {len(journal.counts())} unfinished paper(s) were already checked')
        if journal.outdated:
            announce(f'♻️  The options or the verification logic changed: {journal.outdated} stored references of '
                     'unfinished papers are checked again')

    if research_run is not None:
        research_run.input_specs = list(input_specs)
        research_run.restore_counters(list(result_map.values()), journal.counts() if journal is not None else None)
        research_run.begin_progress(len(result_map), len(input_specs))
        research_run.write_manifest('running')
    stop_requested = research_run.stop_requested if research_run is not None else (lambda: False)
    state = _RunState(
        progress=research_run.progress if research_run is not None else RunProgress(),
        stop_requested=stop_requested, journal=journal, progress_only=progress_only,
    )
    if claim_check is not None:
        claim_check.should_stop = stop_requested

    reporter = BulkProgressReporter(total_papers=len(input_specs), progress_only=progress_only)
    # Fast-forward reporter counts for already-completed papers
    for prev_result in result_map.values():
        reporter.completed_papers += 1
        reporter.total_references += prev_result.references_processed
        reporter.total_errors += prev_result.total_errors_found
        reporter.total_warnings += prev_result.total_warnings_found
        reporter.total_info += prev_result.total_info_found
        reporter.total_unverified += prev_result.total_unverified_refs
    extraction_batcher = BulkLLMExtractionBatcher(enabled=bool(getattr(root_checker, 'llm_enabled', False)))
    hallucination_pool = AsyncHallucinationPool(max_workers=4)
    job_queue: Queue[Any] = Queue()
    result_queue: Queue[tuple] = Queue()

    remaining = 0
    for index, input_spec in enumerate(input_specs):
        if index not in result_map:
            job_queue.put(BulkPaperJob(index=index, input_spec=input_spec))
            remaining += 1

    if research_run is not None and research_run.export is not None and research_run.retry_indeterminate:
        # Before new papers: re-ask the sources that could not answer for
        # references of papers already in the export.
        # Results of an earlier session may hold the failed answers, so they are not used here.
        asked_again = BulkVerificationCache()
        _retry_indeterminate_references(
            config, research_run, asked_again, hallucination_pool, debug_mode=debug_mode,
        )
        verification_cache.update(asked_again)

    if remaining == 0:
        announce('All papers already completed in checkpoint. Generating final report.')

    if claim_check is not None:
        claim_check.start_files(resume=bool(result_map))

    out_of_time = False
    if remaining > 0:
        paper_worker_count = min(PAPER_WORKERS, remaining)
        # Per-API semaphores inside EnhancedHybridChecker now handle rate limiting
        # independently for each API, so we no longer need a global semaphore.

        def worker() -> None:
            checker = config.create_worker_checker()
            checker.research_run = research_run
            checker.claim_check = claim_check
            checker.ai_checks = ai_checks
            checker._run_state = state
            if research_run is not None:
                research_run.register_worker(checker)
                # Per-run NCBI contact details for the PubMed source (the web
                # UI passes them per run rather than through the environment).
                hybrid = getattr(checker, 'non_arxiv_checker', None)
                if hybrid is not None and hasattr(hybrid, 'set_contact_credentials'):
                    hybrid.set_contact_credentials(research_run.contact_email, research_run.ncbi_api_key)
            while True:
                job = job_queue.get()
                try:
                    if job is None:
                        return
                    if stop_requested():
                        # The paper is not started and is not checkpointed, so
                        # a resumed run picks it up.
                        result_queue.put((None, None))
                        continue
                    if not wait_until(job.not_before, stop_requested):
                        result_queue.put((None, None))
                        continue
                    announce(f'⏳ {dt.datetime.now().strftime("%H:%M:%S")} [{job.index + 1}/{len(input_specs)}] Starting: {job.input_spec}')
                    try:
                        result, pending_halluc = _process_bulk_paper_job(
                            checker=checker,
                            job=job,
                            debug_mode=debug_mode,
                            extraction_batcher=extraction_batcher,
                            hallucination_pool=hallucination_pool,
                            verification_cache=verification_cache,
                        )
                        result.ai_checks = run_for_paper(
                            ai_checks, checker, checker.current_paper, job.input_spec, printer=lambda _line: None)
                    except RunStopped:
                        # What was looked up is stored; the paper goes on from there on resume.
                        result_queue.put((None, None))
                        continue
                    except Exception as exc:
                        logger.error('Unhandled exception in bulk worker for %s: %s', job.input_spec, exc)
                        _record_bulk_crash(exc, 'bulk_worker')
                        _reset_worker_state(checker)
                        checker.fatal_error = True
                        checker.fatal_error_message = str(exc)
                        result = _build_bulk_result(checker, job, job.input_spec, job.input_spec, time.perf_counter())
                        pending_halluc = []
                    if result.fatal_error and not job.not_before and _refused_for_now(result.fatal_error_message):
                        # Asked again when the other papers are done, before it counts as failed.
                        announce(f'⏸  {job.input_spec}: the reference list could not be fetched now '
                                 f'({result.fatal_error_message.split(":", 1)[0]}); tried again at the end of the run')
                        job_queue.put(BulkPaperJob(job.index, job.input_spec, time.monotonic() + ASK_AGAIN_SECONDS))
                        continue
                    result_queue.put((result, pending_halluc))
                finally:
                    job_queue.task_done()

        threads = [threading.Thread(target=worker, name=f'BulkPaperWorker-{index + 1}', daemon=True) for index in range(paper_worker_count)]
        for thread in threads:
            thread.start()

        completed = 0
        interrupted = False
        stop_at: Optional[float] = None     # when a run that was asked to stop no longer waits

        def is_out_of_time() -> bool:
            nonlocal stop_at
            if stop_at is None and stop_requested():
                stop_at = time.monotonic() + STOP_GRACE_SECONDS
            return stop_at is not None and time.monotonic() >= stop_at

        try:
            with _Heartbeat(research_run):
                while completed < remaining:
                    if is_out_of_time():
                        out_of_time = True
                        break
                    try:  # in short steps: Ctrl-C cannot interrupt an untimed get on Windows
                        result, pending_halluc = result_queue.get(timeout=0.5)
                    except Empty:
                        continue
                    completed += 1
                    if result is None:
                        continue
                    # Finalize hallucination assessments (waits for pending LLM
                    # futures) before reporting.  While we wait here, worker
                    # threads are already verifying the next paper.
                    reference_entries = list(result.errors)
                    try:
                        _finalize_hallucination_on_result(result, pending_halluc, give_up=is_out_of_time)
                    except RunStopped:
                        continue
                    if claim_check is not None:
                        if stop_requested():
                            continue  # its citation check could take minutes; the lookups are stored
                        claim_check.complete(result.index, reference_entries)
                        if getattr(claim_check, 'cut_short', False):
                            continue
                    result_map[result.index] = result
                    reporter.report(result)
                    if research_run is not None and research_run.export is not None:
                        # Reference rows are written before the checkpoint entry, so a
                        # run killed in between redoes this paper instead of losing it.
                        fallback = _research_fallback_paper(result, research_run)
                        research_run.complete_paper(
                            result.index, fallback,
                            llm_entries=[task[1] for task in pending_halluc],
                        )
                    elif research_run is not None and result.fatal_error:
                        research_run.papers_failed += 1
                    if research_run is None or research_run.export is None:
                        state.progress.finish_paper(result.input_spec, result.references_processed)
                    # Save to checkpoint incrementally
                    if checkpoint_path:
                        _save_checkpoint(checkpoint_path, result)
                    if research_run is not None:
                        research_run.report_progress(len(result_map), len(input_specs))
        except KeyboardInterrupt:
            if research_run is not None and research_run.export is not None:
                raise  # the export is flushed per paper and resumes from there
            interrupted = root_checker.interrupted = True
        finally:
            # Only now: a paper that was refused goes back into the queue.
            for _ in range(paper_worker_count):
                job_queue.put(None)

        if interrupted:
            _finish_interrupted_bulk_run(root_checker, result_map, len(input_specs), checkpoint_path)
        if not out_of_time:
            job_queue.join()
            # Worker threads should have finished by now; use a generous
            # timeout as a safety net so we never hang indefinitely.
            for thread in threads:
                thread.join(timeout=30.0)
    # A stop that came when everything was done changes nothing.
    stopped = research_run is not None and research_run.cancelled and (
        len(result_map) < len(input_specs) or research_run.retry_cut_short)
    if research_run is not None:
        research_run.cancelled = stopped
    if journal is not None:
        journal.close(delete=not stopped)
    if stopped:
        root_checker.interrupted = True
        # First what a resume needs; the tables below take longer for a large export.
        research_run.write_manifest(_stopped_status(research_run), exit_code=research_run.stop_exit_code)
    extraction_batcher.close()
    hallucination_pool.shutdown(wait=not out_of_time)
    if claim_check is not None:
        claim_check.finish_files()
        claim_check.close()

    # Cache stats (use raw attributes to avoid lock contention with daemon threads)
    if verification_cache.hits > 0 or len(verification_cache._cache) > 0:
        total = verification_cache.hits + verification_cache.misses
        pct = f'{verification_cache.hits / total * 100:.0f}%' if total else '0%'
        announce(
            f'   Reference cache: {len(verification_cache._cache)} entries, '
            f'{verification_cache.hits} hits / {total} lookups ({pct})'
        )

    ordered_results = [result_map[index] for index in sorted(result_map)]
    _apply_bulk_results(root_checker, ordered_results)
    _print_bulk_final_summary(root_checker, progress_only=progress_only)
    if research_run is None or research_run.export is None:
        _print_gaps(ordered_results)
    root_checker.write_all_errors_to_file()
    if root_checker.report_file:
        payload = root_checker._build_structured_report_payload()
        root_checker.write_structured_report(payload=payload)

    # Remove checkpoint file on successful completion unless a caller wants to
    # preserve it as an incremental corpus artifact.
    if research_run is not None and research_run.export is not None:
        if not stopped:
            research_run.export.sort(input_specs)
        summary = research_run.export.finalize()
        if stopped:
            research_run.write_manifest(_stopped_status(research_run), summary=summary,
                                        exit_code=research_run.stop_exit_code)
        else:
            research_run.write_manifest('completed', summary=summary, exit_code=research_run.exit_code())
        overall = summary['overall']
        _print_gaps(ordered_results, overall)
        _safe_print(
            f"Research export: {overall['references_all']} references from {overall['papers_ok']} papers "
            f"({overall['papers_failed']} failed, {overall['papers_no_references']} without references) "
            f"-> {research_run.export.prefix}.*"
        )
        if stopped:
            _print_stopped(research_run, len(result_map), len(input_specs), resumable=True)
        # Keep the checkpoint: re-running the same command is then a no-op
        # that regenerates the tables, and --retry-failed can pick up failures.
        return

    if stopped:
        _print_stopped(research_run, len(result_map), len(input_specs), resumable=bool(checkpoint_path))
        return

    if checkpoint_path and os.getenv('REFCHECKER_KEEP_CHECKPOINT'):
        _safe_print(f'Checkpoint file kept: {os.path.basename(checkpoint_path)}')
    elif checkpoint_path and os.path.exists(checkpoint_path):
        try:
            os.remove(checkpoint_path)
            _safe_print(f'Checkpoint file removed: {os.path.basename(checkpoint_path)}')
        except OSError:
            pass


def _stopped_status(research_run: Any) -> str:
    """Manifest status: ``cancelled`` with the web app's Stop button, else ``stopped``."""
    return 'cancelled' if research_run.stop_reason == REASON_CANCELLED else 'stopped'


def _print_stopped(research_run: Any, papers: int, total: int, resumable: bool) -> None:
    progress = research_run.progress
    lines = [f'\nStopped by {REASON_TEXT.get(research_run.stop_reason, "a request")}: {papers} of {total} papers finished, '
             f'{progress.done} references checked.']
    if resumable:
        lines.append('Everything checked is saved, also for unfinished papers. To continue, resume with the same command.')
    else:
        lines.append('To make a run resumable, add --research-export PREFIX or --report-file PATH.')
    _print_progress('\n'.join(lines))


def _source_answers_now(hybrid: Any, name: str) -> bool:
    """False when source *name* is refusing scripted requests right now.

    Asks the source's checker once (``probe_available``). A source without a
    probe, or a probe that fails for another reason (timeout, outage), counts
    as answering: only a confirmed refusal skips its references.
    """
    instance = getattr(hybrid, name, None) if hybrid is not None else None
    probe = getattr(instance, 'probe_available', None)
    if not callable(probe):
        return True
    try:
        return bool(probe())
    except Exception as exc:  # pragma: no cover - probes catch their own errors
        logger.debug('Probe of %s failed: %s', name, exc)
        return True


def _retry_indeterminate_references(
    config: '_BulkCheckerConfig',
    research_run: Any,
    verification_cache: Optional[BulkVerificationCache],
    hallucination_pool: 'AsyncHallucinationPool',
    debug_mode: bool = False,
) -> Dict[str, int]:
    """``--retry-indeterminate``: re-verify only the references a source failed on.

    Reads the export written so far, picks the rows whose ``source_answers``
    hold a ``failed(...)`` answer, verifies each of those references again
    with the current settings (the same verification, hallucination and row
    code as a fresh paper) and replaces only their verification columns.
    Every other row, and every paper without such a row, is written back
    unchanged; the per-paper counts of affected papers are recomputed, and
    ``finalize`` rewrites the CSV tables and summaries from the result.
    """
    from refchecker.core.corpus import StructuredPaper
    from refchecker.core.research_export import (
        PAPER_STATUS_OK, REFUSED_FAILURE_REASONS, apply_final_assessment, apply_locator_check, build_reference_row,
        merge_retried_row,
        paper_context_from_row, read_jsonl, reference_from_row, row_failed_answers, row_has_failed_answer,
        summarize_paper,
    )

    announce = _print_progress if research_run.progress_only else _safe_print
    export = research_run.export
    papers = read_jsonl(export.papers_jsonl)
    rows = read_jsonl(export.references_jsonl)
    ok_specs = {paper.get('input_spec') for paper in papers if paper.get('status') == PAPER_STATUS_OK}
    # --retry-sources: only the rows where one of the named sources failed.
    wanted = set(getattr(research_run, 'retry_sources', ()) or ())
    candidates = [position for position, row in enumerate(rows)
                  if row.get('input_spec') in ok_specs and row_has_failed_answer(row)
                  and (not wanted or wanted & set(row_failed_answers(row)))]
    stats: Dict[str, Any] = {
        'references_retried': 0, 'papers_affected': 0,
        'recovered': 0, 'still_failed': 0, 'outcome_changed': 0,
        'skipped_source_refusing': 0, 'refusing_sources': [],
    }
    research_run.retry_indeterminate_stats = stats
    if not candidates:
        announce('🔁 --retry-indeterminate: no reference has a failed source answer'
                    + (f" from {', '.join(sorted(wanted))}" if wanted else ''))
        return stats

    checker = config.create_worker_checker()
    checker.research_run = research_run
    checker._run_state = _RunState(progress=RunProgress(), stop_requested=research_run.stop_requested)
    research_run.register_worker(checker)
    hybrid = getattr(checker, 'non_arxiv_checker', None)
    if hybrid is not None and hasattr(hybrid, 'set_contact_credentials'):
        hybrid.set_contact_credentials(research_run.contact_email, research_run.ncbi_api_key)

    # A source that answered with a bot-check page is asked once now. If it
    # still refuses, a reference whose only failed answers are from refusing
    # sources would get the same answer again: it is not re-queried, and the
    # run says so once instead of spending a lookup per reference on it.
    refused = sorted({
        name for position in candidates
        for name, reason in row_failed_answers(rows[position]).items() if reason in REFUSED_FAILURE_REASONS
    })
    refusing = [name for name in refused if not _source_answers_now(hybrid, name)]
    stats['refusing_sources'] = refusing
    targets: Dict[str, List[int]] = {}
    for position in candidates:
        if row_has_failed_answer(rows[position], ignore_sources=refusing):
            targets.setdefault(rows[position].get('input_spec'), []).append(position)
        else:
            stats['skipped_source_refusing'] += 1
    stats['papers_affected'] = len(targets)
    if refusing:
        announce(f"🔁 --retry-indeterminate: {', '.join(refusing)} still refuses scripted requests "
                    f"(bot check); {stats['skipped_source_refusing']} reference(s) whose only failed answer "
                    f"is from it are kept as they are")
    total = sum(len(positions) for positions in targets.values())
    if not total:
        announce('🔁 --retry-indeterminate: no reference has a failed answer that asking again could settle')
        return stats
    announce(f'🔁 --retry-indeterminate: re-verifying {total} reference(s) with a failed source answer '
                f'in {len(targets)} paper(s)')
    paper_by_spec = {paper.get('input_spec'): paper for paper in papers}
    from refchecker.core.research_export import RETRY_CHECKPOINT_SECONDS
    saved_at = time.perf_counter()
    papers_done = 0
    research_run.report_retry_progress(0, total, 0, 0, len(targets))

    for spec, positions in targets.items():
        if research_run.stop_requested():
            research_run.retry_cut_short = True
            break
        if papers_done and time.perf_counter() - saved_at >= RETRY_CHECKPOINT_SECONDS:
            # Save what has been re-verified so far: a pass stopped part-way
            # (container reclaimed, crash) keeps it, and running the pass
            # again re-asks only the references that still hold a failed answer.
            export.replace_all(papers, rows)
            research_run.write_manifest('running')
            saved_at = time.perf_counter()
        _reset_worker_state(checker)
        checker._last_reference_results = []
        paper_row = paper_by_spec.get(spec) or {}
        year = paper_row.get('paper_year')
        paper = StructuredPaper(
            str(paper_row.get('paper_id') or spec), title=paper_row.get('paper_title') or '',
            year=int(year) if str(year or '').isdigit() else None, venue=paper_row.get('paper_venue') or '',
            canonical_url=paper_row.get('paper_url') or '',
        )
        paper._input_spec = spec
        references = [reference_from_row(rows[position]) for position in positions]
        for reference, position in zip(references, positions):
            reference[REPEATS_KEY] = rows[position].get('repeats_ref_index') or None
        checker.batch_prefetch_arxiv_references(references)
        _batch_prefetch_ss_metadata(references, checker, verification_cache)
        done_before = stats['references_retried']
        try:
            _verify_bibliography_silent(
                checker, paper, references, debug_mode=debug_mode, verification_cache=verification_cache,
                on_checked=lambda count: research_run.report_retry_progress(
                    done_before + count, total, stats['recovered'], papers_done, len(targets)))
        except RunStopped:
            research_run.retry_cut_short = True  # this paper keeps its rows
            break
        pending = _submit_hallucination_assessments_async(checker, hallucination_pool)
        result = _build_bulk_result(checker, BulkPaperJob(index=-1, input_spec=spec),
                                    paper.get_short_id(), paper.title, time.perf_counter())
        _finalize_hallucination_on_result(result, pending)
        llm_ids = {id(task[1]) for task in pending}
        entry_by_reference = {
            id(entry.get('original_reference')): entry
            for entry in checker.errors if entry.get('original_reference') is not None
        }
        for position, (reference, outcome_tuple, was_cached) in zip(positions, checker._last_reference_results):
            errors, reference_url, verified_data = outcome_tuple
            cache_key = _normalize_cache_key(reference)
            trace = reference.get('_source_trace')
            if trace:
                research_run.remember_trace(cache_key, trace)
            else:
                trace = research_run.recall_trace(cache_key)
            old = rows[position]
            fresh = build_reference_row(
                paper_context_from_row(old), old.get('ref_index'), reference, errors, reference_url, verified_data,
                source_trace=trace, min_negative_sources=research_run.min_negative_sources, from_cache=was_cached,
                count_sources=getattr(research_run, 'not_found_sources', ()),
                find_place=_place_finder(checker, reference),
            )
            apply_locator_check(fresh, reference, _locator_checker(checker, research_run))
            entry = entry_by_reference.get(id(reference))
            apply_final_assessment(fresh, entry, llm_stage=id(entry) in llm_ids if entry is not None else False)
            merged = merge_retried_row(old, fresh)
            stats['references_retried'] += 1
            if row_has_failed_answer(merged, ignore_sources=refusing):
                stats['still_failed'] += 1
            else:
                stats['recovered'] += 1
            if merged.get('outcome') != old.get('outcome'):
                stats['outcome_changed'] += 1
            rows[position] = merged
        if paper_row:
            updated = summarize_paper(paper_row, [row for row in rows if row.get('input_spec') == spec])
            papers[papers.index(paper_row)] = updated
            paper_by_spec[spec] = updated
        papers_done += 1
        research_run.report_retry_progress(stats['references_retried'], total, stats['recovered'],
                                           papers_done, len(targets))

    export.replace_all(papers, rows)
    research_run.report_retry_progress(stats['references_retried'], total, stats['recovered'],
                                       papers_done, len(targets), final=True)
    announce(
        f"🔁 --retry-indeterminate: {stats['references_retried']} re-verified, {stats['recovered']} now answered by "
        f"every source, {stats['still_failed']} still with a failed source"
        + ('' if research_run.progress_only else f", {stats['outcome_changed']} changed outcome")
    )
    return stats


def _process_bulk_paper_job(
    *,
    checker: Any,
    job: BulkPaperJob,
    debug_mode: bool,
    extraction_batcher: BulkLLMExtractionBatcher,
    hallucination_pool: AsyncHallucinationPool,
    verification_cache: BulkVerificationCache,
) -> tuple:
    start_time = time.perf_counter()
    _reset_worker_state(checker)

    paper = None
    paper_id = ''
    title = ''
    try:
        from refchecker.core.refchecker import resolve_input_spec

        research_run = getattr(checker, 'research_run', None)
        checker.extraction_method = ''
        checker._last_reference_results = []
        checker._repeated_references = 0
        checker._research_extraction_notes = []
        structured = _resolve_structured_spec(checker, job, research_run)
        if structured is not None:
            return _process_structured_paper(
                checker=checker, job=job, structured=structured, debug_mode=debug_mode,
                extraction_batcher=extraction_batcher, hallucination_pool=hallucination_pool, verification_cache=verification_cache,
                start_time=start_time, research_run=research_run,
            )
        if checker.fatal_error:
            return _build_bulk_result(checker, job, job.input_spec, job.input_spec, start_time), []

        resolved_paper_id, local_path = resolve_input_spec(job.input_spec)
        if resolved_paper_id:
            paper = checker.get_paper_metadata(resolved_paper_id)
            if not paper:
                checker.fatal_error = True
                checker.fatal_error_message = f'Could not find paper with ID: {resolved_paper_id}'
                paper_id = resolved_paper_id
                title = resolved_paper_id
                _record_bulk_extraction_failure(checker, None, job)
                return _build_bulk_result(checker, job, paper_id, title, start_time), []
        else:
            paper = checker._create_local_file_paper(local_path)

        paper._input_spec = job.input_spec
        checker.current_paper = paper
        paper_id = paper.get_short_id()
        title = getattr(paper, 'title', '') or paper_id or job.input_spec
        source_url = checker._get_source_paper_url(paper) if hasattr(checker, '_get_source_paper_url') else job.input_spec

        phase_times: Dict[str, float] = {}
        _t = time.perf_counter()

        # Check bibliography cache
        from refchecker.utils.cache_utils import cached_bibliography, cache_bibliography, llm_cache_identity_from_extractor
        llm_cache_identity = llm_cache_identity_from_extractor(checker.llm_extractor)
        bibliography = cached_bibliography(checker.cache_dir, job.input_spec, llm_cache_identity)
        if bibliography is not None:
            phase_times['extract_bib'] = time.perf_counter() - _t
            checker.extraction_method = 'bibliography_cache'
        else:
            bibliography = extract_bibliography_bulk(checker, paper, debug_mode=debug_mode, extraction_batcher=extraction_batcher)
            cache_bibliography(checker.cache_dir, job.input_spec, bibliography, llm_cache_identity,
                               problems=checker.extraction_problems)
            phase_times['extract_bib'] = time.perf_counter() - _t
        if checker.fatal_error or not bibliography:
            # No references for this paper: record it explicitly (shared record
            # layout with the CLI path) and let the run continue with the next paper.
            _record_bulk_extraction_failure(checker, paper, job)
            checker.total_papers_processed = 1
            return _build_bulk_result(checker, job, paper_id, title, start_time, source_url=source_url), []

        checker._repeated_references = mark_repeated_references(bibliography)
        _begin_paper(checker, job.input_spec, bibliography)
        unchecked = _still_to_check(checker, bibliography)

        checker.total_papers_processed = 1
        checker.total_references_processed = len(bibliography)
        checker.total_arxiv_refs = sum(1 for ref in bibliography if ref.get('type') == 'arxiv')
        checker.total_non_arxiv_refs = sum(1 for ref in bibliography if ref.get('type') == 'non-arxiv')
        checker.total_other_refs = sum(1 for ref in bibliography if ref.get('type') == 'other')

        _t = time.perf_counter()
        checker.batch_prefetch_arxiv_references(unchecked)
        phase_times['prefetch_arxiv'] = time.perf_counter() - _t

        _t = time.perf_counter()
        _batch_prefetch_ss_metadata(unchecked, checker, verification_cache)
        phase_times['prefetch_ss'] = time.perf_counter() - _t

        _t = time.perf_counter()
        _verify_bibliography_silent(checker, paper, bibliography, debug_mode=debug_mode, verification_cache=verification_cache)
        phase_times['verify_refs'] = time.perf_counter() - _t

        _t = time.perf_counter()
        pending_halluc = _submit_hallucination_assessments_async(checker, hallucination_pool)
        phase_times['hallucination_submit'] = time.perf_counter() - _t
        # Hallucination LLM calls run concurrently in the pool.  The
        # main loop will wait for and apply results before reporting.
        _stage_research_rows(checker, job, paper, research_run, verification_cache)
        _stage_claim_check(checker, job, paper)

        # Print phase timing and API stats for this paper
        total_elapsed = time.perf_counter() - start_time
        phase_times['total'] = total_elapsed
        hybrid_checker = getattr(checker, 'non_arxiv_checker', None)
        api_stats = getattr(hybrid_checker, 'api_stats', {}) if hybrid_checker else {}
        # Failed lookups per source hint at the findings, so --progress-only leaves this out.
        details = (lambda _text: None) if _progress_only(checker) else _safe_print
        details(f'   ⏱️  PHASE TIMING [{paper_id}] ({len(bibliography)} refs):')
        for phase, dur in phase_times.items():
            pct = dur / total_elapsed * 100 if total_elapsed > 0 else 0
            details(f'      {phase:<20s} {dur:>7.1f}s  ({pct:>5.1f}%)')
        if api_stats:
            details(f'   📊 API STATS [{paper_id}]:')
            for api_name, stats in sorted(api_stats.items()):
                total = stats['success'] + stats['failure']
                if total > 0:
                    cum_time = getattr(hybrid_checker, '_api_total_time', {}).get(api_name, 0)
                    sem_wait = getattr(hybrid_checker, '_api_sem_wait_time', {}).get(api_name, 0)
                    details(
                        f'      {api_name:<20s} ok={stats["success"]:<4d} fail={stats["failure"]:<4d} '
                        f'throttled={stats["throttled"]:<3d} avg={stats["avg_time"]:.2f}s '
                        f'total_calls={total} cum_time={cum_time:.1f}s sem_wait={sem_wait:.1f}s'
                    )
            retry_sleep = getattr(hybrid_checker, '_api_retry_sleep_time', 0)
            if retry_sleep > 0:
                details(f'      {"retry_sleep":<20s} {retry_sleep:.1f}s (cumulative across all threads)')

        actual_errors = checker.total_errors_found
        warnings = checker.total_warnings_found
        info = checker.total_info_found
        checker.papers_with_errors = 1 if actual_errors else 0
        checker.papers_with_warnings = 1 if warnings else 0
        checker.papers_with_info = 1 if info else 0
        result = _build_bulk_result(checker, job, paper_id, title, start_time, source_url=source_url)
        return result, pending_halluc
    except RunStopped:
        raise
    except Exception as exc:
        logger.error('Bulk paper job failed for %s: %s', job.input_spec, exc)
        _record_bulk_crash(exc, 'paper_job')
        checker.fatal_error = True
        checker.fatal_error_message = str(exc)
        return _build_bulk_result(checker, job, paper_id or job.input_spec, title or job.input_spec, start_time), []


def _progress_only(checker: Any) -> bool:
    return bool(getattr(getattr(checker, '_run_state', None), 'progress_only', False))


def _resolve_structured_spec(checker: Any, job: BulkPaperJob, research_run: Any) -> Any:
    """Fetch a structured reference list for DOI/PMID/PMCID/OpenAlex specs.

    Returns a ``StructuredResult`` or ``None`` when the spec is not a
    structured identifier. On failure sets ``checker.fatal_error`` with a
    message that says whether the paper has no reference list or the source
    could not be reached.
    """
    from refchecker.core import corpus

    supplied = _supplied_list(research_run, job.input_spec)
    if supplied is not None:  # the user gave the list: nothing is fetched
        from refchecker.core.reference_lists import as_paper
        return as_paper(supplied)
    spec_type, identifier = corpus.detect_spec_type(job.input_spec)
    if spec_type not in corpus.STRUCTURED_SPEC_TYPES:
        return None
    sources = research_run.structured_sources if research_run is not None else corpus.DEFAULT_STRUCTURED_SOURCES
    # A research export has its own status for a paper that could not be asked for.
    exporting = getattr(research_run, 'export', None) is not None
    if not sources:
        checker.fatal_error = True
        checker.fatal_error_message = (
            f'{job.input_spec}: structured reference sources are disabled (--structured-sources none); '
            'provide a PDF, arXiv id or source file instead.'
        )
        if not exporting:
            _record_bulk_extraction_failure(checker, None, job)
        return None
    try:
        with corpus.contact_credentials(getattr(research_run, 'contact_email', None),
                                        getattr(research_run, 'ncbi_api_key', None)):
            return corpus.fetch_structured_paper(spec_type, identifier, sources=sources)
    except corpus.SourceUnavailable as exc:
        # Throttling (every failed attempt a 429) is reported apart from an
        # outage; both are failed papers that --retry-failed picks up.
        checker.fatal_error = True
        prefix = 'rate_limited' if getattr(exc, 'rate_limited', False) else 'source_unavailable'
        checker.fatal_error_message = f'{prefix}: {exc}'
        if not exporting:
            _record_bulk_extraction_failure(checker, None, job)
    except LookupError as exc:
        checker.fatal_error = True
        prefix = 'no_references_expected' if isinstance(exc, corpus.NoReferencesExpected) else 'no_structured_references'
        checker.fatal_error_message = f'{prefix}: {exc}'
        checker.last_bibliography_extraction_method = 'structured source'
        _record_bulk_extraction_failure(checker, None, job)
    return None


def fetch_structured_references(checker: Any, spec_type: str, identifier: str) -> Any:
    """The deposited reference list of one DOI, PMID, PMCID or OpenAlex work, ready to check.

    Raises ``LookupError`` when no source holds a list and
    ``corpus.SourceUnavailable`` when the sources could not be asked.
    """
    from refchecker.core import corpus

    result = corpus.fetch_structured_paper(spec_type, identifier, sources=corpus.DEFAULT_STRUCTURED_SOURCES)
    result.references = _parse_unstructured_references(
        checker, list(result.references), BulkLLMExtractionBatcher(enabled=False))
    return result


#: What a structured source said about a reference besides its citation string.
_DEPOSIT_KEYS = ('pmid', 'pmcid', 'doi_source', 'deposit_source', 'crossref_doi_asserted_by',
                 'cited_volume', 'cited_first_page', 'cited_last_page', 'cited_issue')


def _parse_citation_string(original: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Parse one untagged citation string with the shared deterministic parser.

    Returns the reference with parsed fields and ``extraction_confidence='low'``,
    or None when the string gave nothing. When it holds no title the title
    stays empty, never a guess, and the authors, year and DOI that were found
    are kept so the DOI can still be looked up. Identifiers the source supplied
    win over anything found in the string.
    """
    from refchecker.utils.plaintext_reference_parser import parse_citation_string

    try:
        parsed = parse_citation_string(original.get('raw_text') or '')
    except Exception as exc:  # heuristics must never abort a paper
        logger.debug('Deterministic citation parsing failed: %s', exc)
        return None
    if not parsed:
        return None
    title = (parsed.get('title') or '').strip()
    if len(title) < 8 and parsed.get('layout') != 'vancouver':
        title = ''
    if not (title or parsed.get('authors') or parsed.get('venue') or parsed.get('doi') or parsed.get('arxiv_id')):
        return None
    combined = dict(original)
    combined['title'] = title
    combined['authors'] = original.get('authors') or parsed.get('authors') or []
    combined['year'] = original.get('year') or parsed.get('year')
    venue = original.get('venue') or parsed.get('venue') or ''
    combined['venue'] = combined['journal'] = venue
    combined['doi'] = original.get('doi') or parsed.get('doi') or ''
    arxiv_id = parsed.get('arxiv_id') or ''
    url = original.get('url') or parsed.get('url') or ''
    if not url and arxiv_id:
        url = f'https://arxiv.org/abs/{arxiv_id}'
    elif not url and combined['doi']:
        url = f"https://doi.org/{combined['doi']}"
    combined['url'] = url
    if arxiv_id or 'arxiv.org' in url.lower():
        combined['type'] = 'arxiv'
    else:
        combined['type'] = 'non-arxiv' if (title or combined['doi'] or url) else 'other'
    for key in ('cited_volume', 'cited_issue', 'cited_first_page', 'cited_last_page'):
        if parsed.get(key) and not combined.get(key):
            combined[key] = parsed[key]
    combined['extraction_confidence'] = 'low'
    combined['reference_extraction_method'] = parsed.get('extraction_method') or 'plaintext-heuristic'
    return combined


def _parse_unstructured_references(
    checker: Any,
    references: List[Dict[str, Any]],
    extraction_batcher: BulkLLMExtractionBatcher,
) -> List[Dict[str, Any]]:
    """Parse references that a structured source supplied only as a citation string.

    Some publishers deposit unstructured strings with Crossref, and JATS allows
    untagged ``mixed-citation`` text. With an LLM extractor they are parsed by
    it. Otherwise, or when the LLM result cannot be aligned one-to-one, the
    shared deterministic plain-text parser is used and the reference is marked
    ``extraction_confidence='low'``. Strings neither can parse stay unparsed
    and are reported as ``not_checked``.
    """
    pending = [
        index for index, ref in enumerate(references)
        if not ref.get('title') and ref.get('raw_text') and not ref.get('raw_text_synthesized')
    ]
    if not pending:
        return references
    notes = getattr(checker, '_research_extraction_notes', None)
    if notes is None:
        notes = checker._research_extraction_notes = []
    merged = list(references)

    if getattr(checker, 'llm_extractor', None):
        text = '\n'.join(f'[{position}] {references[index]["raw_text"]}' for position, index in enumerate(pending, 1))
        try:
            parsed = extraction_batcher.extract_references(checker, text)
        except Exception as exc:
            logger.warning('Could not parse unstructured deposited references: %s', exc)
            parsed = []
        if len(parsed) == len(pending):
            for index, parsed_ref in zip(pending, parsed):
                original = references[index]
                combined = dict(parsed_ref)
                combined['raw_text'] = original.get('raw_text') or combined.get('raw_text', '')
                if original.get('doi'):
                    combined['doi'] = original['doi']
                    if not combined.get('url'):
                        combined['url'] = original.get('url') or ''
                combined.setdefault('type', 'non-arxiv')
                for key in _DEPOSIT_KEYS:
                    if original.get(key) and not combined.get(key):
                        combined[key] = original[key]
                merged[index] = combined
            checker.extraction_method = f'{checker.extraction_method}+llm'
            notes.append(f'{len(pending)} untagged citation strings parsed with the LLM extractor')
            return merged
        notes.append(
            f'LLM parsing of {len(pending)} untagged citation strings returned {len(parsed)} entries; '
            'discarded to avoid misaligning identifiers'
        )

    parsed_count = 0
    changed = False
    for index in pending:
        combined = _parse_citation_string(references[index])
        if combined is not None:
            merged[index] = combined
            changed = True
            if combined['title'] or combined['doi'] or combined['url'] or combined.get('pmid'):
                parsed_count += 1
    if parsed_count:
        notes.append(
            f'{parsed_count} of {len(references)} references were untagged citation strings parsed with '
            'deterministic heuristics (extraction_confidence=low)'
        )
    if parsed_count < len(pending):
        notes.append(
            f'{len(pending) - parsed_count} untagged citation strings could not be parsed and are reported as not_checked'
        )
    return merged if changed else references


def _process_structured_paper(
    *,
    checker: Any,
    job: BulkPaperJob,
    structured: Any,
    debug_mode: bool,
    extraction_batcher: BulkLLMExtractionBatcher,
    hallucination_pool: AsyncHallucinationPool,
    verification_cache: BulkVerificationCache,
    start_time: float,
    research_run: Any,
) -> tuple:
    """Verify a paper whose references came from a structured source.

    Uses exactly the same verification, hallucination and recording calls as
    PDF/LaTeX papers; only the extraction step differs.
    """
    paper = structured.paper
    paper._input_spec = job.input_spec
    checker.current_paper = paper
    paper_id = paper.get_short_id()
    title = paper.title or paper_id
    source_url = paper.canonical_url or job.input_spec
    checker.extraction_method = structured.extraction_method
    checker._research_extraction_notes = list(structured.notes)

    bibliography = _parse_unstructured_references(checker, list(structured.references), extraction_batcher)
    checker._repeated_references = mark_repeated_references(bibliography)
    _begin_paper(checker, job.input_spec, bibliography)

    checker.total_papers_processed = 1
    checker.total_references_processed = len(bibliography)
    checker.total_arxiv_refs = sum(1 for ref in bibliography if ref.get('type') == 'arxiv')
    checker.total_non_arxiv_refs = sum(1 for ref in bibliography if ref.get('type') == 'non-arxiv')
    checker.total_other_refs = sum(1 for ref in bibliography if ref.get('type') == 'other')

    # A citation string that was never parsed into a title or identifier
    # cannot be looked up; sending it to the sources would only produce a
    # meaningless "not found". Keep it in the export as not_checked.
    def _searchable(ref: Dict[str, Any]) -> bool:
        return bool((ref.get('title') or '').strip() or ref.get('doi') or ref.get('url') or ref.get('pmid'))

    searchable = [ref for ref in bibliography if _searchable(ref)]
    _count_checked(checker, len(bibliography) - len(searchable), looked_up=False)
    unchecked = _still_to_check(checker, searchable)
    checker.batch_prefetch_arxiv_references(unchecked)
    _batch_prefetch_ss_metadata(unchecked, checker, verification_cache)
    _verify_bibliography_silent(checker, paper, searchable, debug_mode=debug_mode, verification_cache=verification_cache)
    verified_by_id = {id(reference): (reference, result, cached) for reference, result, cached in checker._last_reference_results}
    checker._last_reference_results = [
        verified_by_id.get(id(ref), (ref, (None, None, None), False)) for ref in bibliography
    ]
    pending_halluc = _submit_hallucination_assessments_async(checker, hallucination_pool)
    _stage_research_rows(checker, job, paper, research_run, verification_cache)
    _stage_claim_check(checker, job, paper)

    checker.papers_with_errors = 1 if checker.total_errors_found else 0
    checker.papers_with_warnings = 1 if checker.total_warnings_found else 0
    checker.papers_with_info = 1 if checker.total_info_found else 0
    result = _build_bulk_result(checker, job, paper_id, title, start_time, source_url=source_url)
    return result, pending_halluc


def _list_origin(research_run: Any, spec: str) -> Dict[str, str]:
    supplied = _supplied_list(research_run, spec)
    return {'list_source': supplied.source, 'list_retrieved': supplied.retrieved} if supplied is not None else {}


def _research_paper_context(checker: Any, job: BulkPaperJob, paper: Any, research_run: Any) -> Dict[str, Any]:
    from refchecker.core.corpus import detect_spec_type

    strata = dict((research_run.strata or {}).get(job.input_spec) or {}) if research_run is not None else {}
    paper_year = None
    if paper is not None and getattr(paper, 'year_known', True):
        paper_year = getattr(getattr(paper, 'published', None), 'year', None)
    if paper is not None and (getattr(paper, 'file_path', None) and not getattr(paper, 'is_url', False)):
        paper_year = None  # local files carry the current year as a placeholder
    venue = (getattr(paper, 'venue', '') or '') if paper is not None else ''
    return {
        'paper_id': paper.get_short_id() if paper is not None else job.input_spec,
        'input_spec': job.input_spec,
        'spec_type': detect_spec_type(job.input_spec)[0],
        'paper_title': (getattr(paper, 'title', '') or '') if paper is not None else '',
        'paper_year': strata.get('year') or paper_year,
        'paper_venue': strata.get('venue') or venue,
        'paper_url': checker._get_source_paper_url(paper) if paper is not None and hasattr(checker, '_get_source_paper_url') else job.input_spec,
        'extraction_method': getattr(checker, 'extraction_method', '') or '',
        'extraction_notes': '; '.join([*(getattr(checker, '_research_extraction_notes', None) or []),
                                       *(getattr(checker, 'extraction_problems', None) or [])]),
        **_list_origin(research_run, job.input_spec),
        'n_duplicates_removed': 0,  # kept for readers of older exports: repeats stay in the list
        'n_repeated_references': getattr(checker, '_repeated_references', 0),
        'strata': strata,
    }


def _locator_checker(checker: Any, research_run: Any) -> Any:
    """The worker's occupied-locator checker, sharing its PubMed client and contact details."""
    existing = getattr(checker, '_locator_checker', None)
    if existing is not None:
        return existing
    from refchecker.core.locator_check import LocatorChecker
    hybrid = getattr(checker, 'non_arxiv_checker', None)
    pubmed = getattr(hybrid, 'pubmed', None)
    if pubmed is not None and hasattr(hybrid, '_place_checker'):
        pubmed = hybrid._place_checker().remembering(pubmed)  # what the place check asked is not asked again
    locator = LocatorChecker(pubmed=pubmed, email=getattr(research_run, 'contact_email', None))
    checker._locator_checker = locator
    return locator


def _place_finder(checker: Any, reference: Dict[str, Any]) -> Any:
    find = getattr(getattr(checker, 'non_arxiv_checker', None), 'find_cited_place', None)
    return (lambda: find(reference)) if callable(find) else None


def _stage_research_rows(checker: Any, job: BulkPaperJob, paper: Any, research_run: Any, verification_cache: Optional[BulkVerificationCache]) -> None:
    """Build one export row per reference and hand them to the research run.

    Rows are staged, not written: the hallucination review may still change
    an entry, so the main loop finalizes and writes them.
    """
    if research_run is None or research_run.export is None:
        return
    from refchecker.core.research_export import PAPER_STATUS_OK, apply_locator_check, build_reference_row

    context = _research_paper_context(checker, job, paper, research_run)
    entry_by_reference = {
        id(entry.get('original_reference')): entry
        for entry in checker.errors
        if entry.get('original_reference') is not None
    }
    rows: List[Dict[str, Any]] = []
    entries: List[Optional[Dict[str, Any]]] = []
    for index, (reference, result, was_cached) in enumerate(getattr(checker, '_last_reference_results', []) or []):
        errors, reference_url, verified_data = result
        cache_key = _normalize_cache_key(reference)
        trace = reference.get('_source_trace')
        if trace:
            research_run.remember_trace(cache_key, trace)
        else:
            trace = research_run.recall_trace(cache_key)
        row = build_reference_row(
            context, index + 1, reference, errors, reference_url, verified_data,
            source_trace=trace, min_negative_sources=research_run.min_negative_sources, from_cache=was_cached,
            count_sources=getattr(research_run, 'not_found_sources', ()),
            find_place=_place_finder(checker, reference),
        )
        apply_locator_check(row, reference, _locator_checker(checker, research_run))
        stored = _stored_results(checker).get(id(reference))
        if stored is not None:
            row['checked_at'] = stored[1]  # looked up in an earlier session
        rows.append(row)
        entries.append(entry_by_reference.get(id(reference)))
    paper_row = dict(context)
    paper_row.pop('strata', None)
    paper_row.update({'status': PAPER_STATUS_OK, 'failure_reason': ''})
    for key, value in (context.get('strata') or {}).items():
        paper_row[f'stratum_{key}'] = value
    research_run.stage_paper(job.index, paper_row, rows, entries)


def _research_fallback_paper(result: BulkPaperResult, research_run: Any) -> Dict[str, Any]:
    """Paper row for a job that produced no staged rows (failed or empty)."""
    from refchecker.core.corpus import detect_spec_type
    from refchecker.core.research_export import PAPER_STATUS_FAILED, PAPER_STATUS_NO_REFERENCES, PAPER_STATUS_OK

    strata = dict((research_run.strata or {}).get(result.input_spec) or {})
    # The shared extraction-failure record (same one the classic reports use)
    # decides between "no references could be extracted" and any other failure.
    extraction_failure = next((entry for entry in result.errors if is_extraction_failure_record(entry)), None)
    row = {
        'paper_id': result.paper_id or result.input_spec,
        'input_spec': result.input_spec,
        'spec_type': detect_spec_type(result.input_spec)[0],
        'status': (
            PAPER_STATUS_NO_REFERENCES if extraction_failure
            else (PAPER_STATUS_FAILED if result.fatal_error else PAPER_STATUS_OK)
        ),
        'failure_reason': (
            extraction_failure.get('error_details', '') if extraction_failure
            else ((result.fatal_error_message or '') if result.fatal_error else '')
        ),
        'paper_title': result.title if result.title != result.input_spec else '',
        'paper_year': strata.get('year') or None,
        'paper_venue': strata.get('venue') or '',
        'paper_url': result.source_url,
        'extraction_method': (extraction_failure or {}).get('extraction_method', '') or '',
        'elapsed_seconds': round(result.elapsed_seconds, 2),
        **_list_origin(research_run, result.input_spec),
        **{key: value for key, value in (result.ai_checks or {}).items() if key in ('ai_detection', 'watermark')},
    }
    for key, value in strata.items():
        row[f'stratum_{key}'] = value
    return row


def _stage_claim_check(checker: Any, job: BulkPaperJob, paper: Any) -> None:
    """Hand a verified paper to the citation check (``--check-claims``), if one was asked for.

    The main loop runs it once the hallucination review has settled the references.
    """
    claim_check = getattr(checker, 'claim_check', None)
    if claim_check is None:
        return
    claim_check.stage(
        job.index, checker, paper,
        [(reference, result) for reference, result, _cached in getattr(checker, '_last_reference_results', []) or []],
        {'id': paper.get_short_id(), 'title': getattr(paper, 'title', '') or '', 'input': job.input_spec},
    )


def _build_bulk_result(checker: Any, job: BulkPaperJob, paper_id: str, title: str, start_time: float, source_url: str = '') -> BulkPaperResult:
    elapsed = time.perf_counter() - start_time
    return BulkPaperResult(
        index=job.index,
        input_spec=job.input_spec,
        paper_id=paper_id,
        title=title,
        source_url=source_url or job.input_spec,
        elapsed_seconds=elapsed,
        references_processed=checker.total_references_processed,
        total_errors_found=checker.total_errors_found,
        total_warnings_found=checker.total_warnings_found,
        total_info_found=checker.total_info_found,
        total_unverified_refs=checker.total_unverified_refs,
        total_arxiv_refs=checker.total_arxiv_refs,
        total_non_arxiv_refs=checker.total_non_arxiv_refs,
        total_other_refs=checker.total_other_refs,
        papers_with_errors=checker.papers_with_errors,
        papers_with_warnings=checker.papers_with_warnings,
        papers_with_info=checker.papers_with_info,
        errors=list(checker.errors),
        fatal_error=checker.fatal_error,
        fatal_error_message=checker.fatal_error_message,
        used_regex_extraction=checker.used_regex_extraction,
        used_unreliable_extraction=checker.used_unreliable_extraction,
        extraction_problems=list(checker.extraction_problems),
        repeated_references=[
            {'number': number, 'repeats': reference[REPEATS_KEY], 'title': reference.get('title') or ''}
            for number, (reference, _result, _cached) in enumerate(getattr(checker, '_last_reference_results', None) or [], 1)
            if reference.get(REPEATS_KEY)
        ],
        supplied_list=_supplied_list_key(getattr(checker, 'research_run', None), job.input_spec),
    )


def _record_bulk_extraction_failure(checker: Any, paper: Any, job: BulkPaperJob) -> None:
    """Add the shared ``extraction_failed`` record for a paper with no references."""
    try:
        checker.record_extraction_failure(
            paper,
            reason=getattr(checker, 'fatal_error_message', None),
            input_spec=job.input_spec,
        )
    except Exception as exc:  # recording must never abort the bulk run
        logger.error('Could not record extraction failure for %s: %s', job.input_spec, exc)


def _reset_worker_state(checker: Any) -> None:
    checker._paper_journal = None
    checker._paper_spec = ''
    checker.current_paper = None
    checker.extraction_failures = []
    checker.extraction_problems = []
    checker.last_bibliography_extraction_method = None
    checker.fatal_error = False
    checker.fatal_error_message = None
    checker.last_download_error = None
    checker.total_papers_processed = 0
    checker.total_references_processed = 0
    checker.papers_with_errors = 0
    checker.papers_with_warnings = 0
    checker.papers_with_info = 0
    checker.total_errors_found = 0
    checker.total_warnings_found = 0
    checker.total_info_found = 0
    checker.total_arxiv_refs = 0
    checker.total_non_arxiv_refs = 0
    checker.total_other_refs = 0
    checker.total_unverified_refs = 0
    checker.used_regex_extraction = False
    checker.used_unreliable_extraction = False
    checker.errors = []
    checker.single_paper_mode = False
    checker.current_paper_info = None


def extract_bibliography_bulk(checker: Any, paper: Any, debug_mode: bool, extraction_batcher: BulkLLMExtractionBatcher) -> List[Dict[str, Any]]:
    paper_id = paper.get_short_id()
    logger.debug('Bulk extracting bibliography for paper %s: %s', paper_id, getattr(paper, 'title', ''))

    checker.extraction_method = ''
    bibtex_content = get_bibtex_content(paper)
    if bibtex_content:
        references = parse_references_bulk(checker, bibtex_content, extraction_batcher)
        if references:
            checker.last_bibliography_extraction_method = (
                'bbl' if is_compiled_latex_bibliography(bibtex_content) else 'bib'
            )
            checker.extraction_method = f'latex_source_{checker.last_bibliography_extraction_method}'
            return references
        if (
            getattr(paper, 'is_latex', False)
            or getattr(paper, 'is_bibtex', False)
            or getattr(paper, 'is_text_refs', False)
        ):
            return references
        # Same fallback order as the CLI path: an unusable source bibliography
        # falls through to the paper's PDF text.
        logger.warning('Source bibliography for %s yielded no references; falling back to PDF text', paper_id)
        checker.fatal_error = False
        checker.fatal_error_message = None

    if hasattr(paper, 'is_text_refs') and paper.is_text_refs:
        checker.extraction_method = 'text_file'
        try:
            bibliography_text = read_text_file(paper.file_path)
            return parse_references_bulk(checker, bibliography_text, extraction_batcher)
        except Exception as exc:
            checker._set_fatal_source_error(paper, f'Failed to read text file ({exc})', debug_mode=debug_mode)
            return []

    if hasattr(paper, 'is_latex') and paper.is_latex:
        text = checker.extract_text_from_latex(paper.file_path)
        latex_format = detect_latex_bibliography_format(text)
        if latex_format['is_latex']:
            latex_references = extract_latex_references(text, paper.file_path)
            if latex_references:
                checker.extraction_method = 'latex_file'
                return latex_references
    elif hasattr(paper, 'is_bibtex') and paper.is_bibtex:
        checker.extraction_method = 'bibtex_file'
        try:
            bib_content = read_text_file(paper.file_path)
            return extract_latex_references(bib_content, paper.file_path)
        except Exception as exc:
            checker._set_fatal_source_error(paper, f'Failed to read BibTeX file ({exc})', debug_mode=debug_mode)
            return []
    else:
        pdf_content = checker.download_pdf(paper)
        if not pdf_content:
            checker._set_fatal_source_error(
                paper,
                checker.last_download_error or 'Could not download PDF content',
                debug_mode=debug_mode,
            )
            return []
        text = checker.extract_text_from_pdf(pdf_content)

    if not text:
        checker._set_fatal_source_error(
            paper,
            f"Could not extract text from {'LaTeX' if hasattr(paper, 'is_latex') and paper.is_latex else 'PDF'} source",
            debug_mode=debug_mode,
        )
        return []

    bibliography_text = checker.find_bibliography_section(text)
    if not bibliography_text:
        # If bibliography not found, try pdftotext as fallback (handles garbled pypdf output)
        if hasattr(paper, 'file_path') and paper.file_path:
            try:
                import subprocess, tempfile, os as _os
                pdf_path = paper.file_path
                if not _os.path.exists(pdf_path):
                    # If it's a URL-based paper, we need to save pdf_content to disk
                    if pdf_content:
                        pdf_content.seek(0)
                        with tempfile.NamedTemporaryFile(suffix='.pdf', delete=False) as tmp:
                            tmp.write(pdf_content.read())
                            pdf_path = tmp.name
                result = subprocess.run(['pdftotext', pdf_path, '-'], capture_output=True, text=True, timeout=60)
                if pdf_path != paper.file_path:
                    _os.unlink(pdf_path)
                if result.returncode == 0 and result.stdout.strip():
                    logger.info("Retrying bibliography extraction with pdftotext fallback")
                    bibliography_text = checker.find_bibliography_section(result.stdout)
            except Exception as e:
                logger.debug(f"pdftotext fallback failed: {e}")
        # Also try for URL-based papers where pdf_content is available
        if not bibliography_text and pdf_content:
            try:
                import subprocess, tempfile, os as _os
                pdf_content.seek(0)
                with tempfile.NamedTemporaryFile(suffix='.pdf', delete=False) as tmp:
                    tmp.write(pdf_content.read())
                    tmp_path = tmp.name
                result = subprocess.run(['pdftotext', tmp_path, '-'], capture_output=True, text=True, timeout=60)
                _os.unlink(tmp_path)
                if result.returncode == 0 and result.stdout.strip():
                    logger.info("Retrying bibliography extraction with pdftotext fallback (from pdf_content)")
                    bibliography_text = checker.find_bibliography_section(result.stdout)
            except Exception as e:
                logger.debug(f"pdftotext fallback from pdf_content failed: {e}")
    if not bibliography_text:
        source_url = checker._get_source_paper_url(paper) if hasattr(checker, '_get_source_paper_url') else paper_id
        _set_reference_extraction_fatal(
            checker,
            'Could not locate a bibliography/references section in the source paper '
            f'(paper_id={paper_id}, source_url={source_url}, extracted_text_chars={len(text or "")}). '
            'PDF text extraction and pdftotext fallback did not produce a recognizable bibliography section.',
        )
        return []
    is_latex_paper = bool(getattr(paper, 'is_latex', False))
    references = parse_references_bulk(checker, bibliography_text, extraction_batcher)
    if references or checker.llm_extractor:
        if is_latex_paper:
            checker.extraction_method = 'latex_file'
        elif getattr(checker, 'used_unreliable_extraction', False):
            checker.extraction_method = 'pdf_text_heuristic'
        elif checker.llm_extractor and not getattr(checker, 'used_regex_extraction', False):
            checker.extraction_method = 'pdf_llm'
        else:
            checker.extraction_method = 'pdf_text_regex'
        return references

    try:
        from refchecker.utils.grobid import extract_pdf_references_with_grobid_fallback

        pdf_path = getattr(paper, 'file_path', None)
        if not pdf_path or not os.path.exists(pdf_path):
            pdf_path = None
        grobid_references, _ = extract_pdf_references_with_grobid_fallback(
            pdf_path=pdf_path,
            pdf_content=pdf_content,
            llm_available=False,
            failure_message=(
                'No LLM configured for PDF reference extraction; falling back to GROBID.'
            ),
        )
        if grobid_references:
            checker.fatal_error = False
            checker.fatal_error_message = None
            checker.extraction_method = 'pdf_grobid'
            return grobid_references
    except Exception as exc:
        logger.debug('GROBID fallback failed for %s: %s', paper_id, exc)

    return references


def parse_references_bulk(checker: Any, bibliography_text: str, extraction_batcher: BulkLLMExtractionBatcher) -> List[Dict[str, Any]]:
    if not bibliography_text:
        _set_reference_extraction_fatal(
            checker,
            'Reference extraction failed because no bibliography text was available',
        )
        return []

    # Compiled LaTeX bibliographies (.bbl thebibliography / biblatex datalists)
    # are parsed deterministically, exactly as the CLI path does.
    latex_references: List[Dict[str, Any]] = []
    if is_compiled_latex_bibliography(bibliography_text):
        references = checker.extract_references_llm_only(bibliography_text)
        if references:
            return references
        try:
            latex_references = extract_latex_references(bibliography_text, None) or []
        except Exception as exc:
            logger.warning('Deterministic LaTeX bibliography parsing failed: %s', exc)
            latex_references = []
        if latex_references:
            validation = validate_parsed_references(latex_references)
            if validation['is_valid'] or not checker.llm_extractor:
                return latex_references

    if detect_bibtex_format(bibliography_text):
        # As in the CLI and WebUI: BibTeX goes to a model only in the LLM-only mode.
        references = checker.parse_references(bibliography_text)
        if references:
            return references

    if checker.llm_extractor:
        references = extraction_batcher.extract_references(checker, bibliography_text)
        if latex_references:
            # Low-quality deterministic parse: keep the LLM result only if better.
            if references and (
                validate_parsed_references(references)['quality_score']
                > validate_parsed_references(latex_references)['quality_score']
            ):
                return references
            return latex_references
        if references:
            return references
        deterministic = _parse_references_deterministic(checker, bibliography_text)
        if deterministic:
            return deterministic
        _set_reference_extraction_fatal(
            checker,
            _zero_reference_message(bibliography_text, 'LLM extraction'),
        )
        return []

    deterministic = _parse_references_deterministic(checker, bibliography_text)
    if deterministic:
        return deterministic

    _set_reference_extraction_fatal(
        checker,
        describe_extraction_failure(extraction_method='text'),
    )
    return []


def _parse_references_deterministic(checker: Any, bibliography_text: str) -> List[Dict[str, Any]]:
    """No-LLM parsing through the shared core parsers (BibTeX, heuristic plain text)."""
    saved_extractor = checker.llm_extractor
    fatal_before = checker.fatal_error
    checker.llm_extractor = None
    try:
        references = checker.parse_references(bibliography_text) or []
    except Exception as exc:
        logger.warning('Deterministic reference parsing failed: %s', exc)
        references = []
    finally:
        checker.llm_extractor = saved_extractor
    # parse_references flags a fatal error when nothing was parsed; the bulk
    # caller decides (it may still have a GROBID fallback to try).
    checker.fatal_error = fatal_before
    return references


def _zero_reference_message(bibliography_text: str, method: str) -> str:
    return (
        f'Reference extraction produced zero references using {method} '
        f'(bibliography_text_chars={len(bibliography_text)}). '
        'The bibliography section was found, but no parser output could be converted into references.'
    )


def _set_reference_extraction_fatal(checker: Any, message: str) -> None:
    checker.fatal_error = True
    checker.fatal_error_message = message
    logger.error(message)


def _batch_prefetch_ss_metadata(bibliography: Sequence[Dict[str, Any]], checker: Any, verification_cache: Optional[BulkVerificationCache]) -> int:
    """Fetch the Semantic Scholar records of cited arXiv papers in a few requests.

    The records only save the shared checker its own requests. The comparison
    is the one every path uses: comparing here against the Semantic Scholar
    record alone reported a title error for a preprint that Semantic Scholar
    holds under the title of its journal version.
    """
    hybrid = getattr(checker, 'non_arxiv_checker', None)
    prefetch = getattr(getattr(hybrid, 'semantic_scholar', None), 'prefetch_papers', None)
    if not callable(prefetch) or getattr(checker, 'db_path', None):
        return 0
    wanted = [ref for ref in bibliography if verification_cache is None or not verification_cache.holds(ref)]
    try:
        return int(prefetch(wanted) or 0)
    except Exception as exc:
        logger.debug('Semantic Scholar prefetch failed: %s', exc)
        return 0


def _verify_bibliography_silent(checker: Any, paper: Any, bibliography: Sequence[Dict[str, Any]], debug_mode: bool, verification_cache: Optional[BulkVerificationCache] = None,
                                on_checked: Optional[Callable[[int], None]] = None) -> None:
    """Look up every reference and record the results. Raises :class:`RunStopped` when the run is asked to stop first.

    *on_checked* is called with the number of references looked up so far.
    """
    paper_errors: List[Dict[str, Any]] = []
    if not bibliography:
        return

    # No global semaphore needed — per-API semaphores inside
    # EnhancedHybridChecker limit concurrent calls to each API independently,
    # so a 429 backoff on one API doesn't block calls to other APIs.
    state = getattr(checker, '_run_state', None)
    journal = getattr(checker, '_paper_journal', None)
    stored = _stored_results(checker)

    def _verify_ref(paper_obj: Any, ref: Dict[str, Any]) -> Any:
        if state is not None and state.stop_requested():
            raise RunStopped
        result = checker.verify_reference(paper_obj, ref)
        if journal is not None:
            journal.save(ref, result)
        _count_checked(checker, 1, looked_up=True)
        return result

    # Results of an earlier session go in the cache, as they did in that session.
    fresh_results: Dict[int, Any] = {
        index: stored[id(reference)][0] for index, reference in enumerate(bibliography) if id(reference) in stored
    }
    if verification_cache is not None:
        for index, result in fresh_results.items():
            verification_cache.put(bibliography[index], result)

    # Split references into cached hits and uncached misses
    cached_results: Dict[int, Any] = {}
    uncached_indices: List[int] = []
    for index, reference in enumerate(bibliography):
        if index in fresh_results:
            continue
        if verification_cache is not None:
            cached = verification_cache.get(reference)
            if cached is not None:
                cached_results[index] = cached
                continue
        uncached_indices.append(index)
    _count_checked(checker, len(cached_results), looked_up=False)

    # Many cited DOIs are fetched from Crossref in a few requests.
    prefetch = getattr(getattr(checker, 'non_arxiv_checker', None), 'prefetch_dois', None)
    if callable(prefetch) and len(uncached_indices) > 1:
        prefetch([bibliography[index] for index in uncached_indices])

    # Verify only uncached references
    if uncached_indices:
        # The same citation listed twice is looked up once.
        repeats: List[int] = []
        if verification_cache is not None:
            seen = set()
            for index in uncached_indices:
                cited = _cited_fingerprint(bibliography[index])
                if cited in seen:
                    repeats.append(index)
                seen.add(cited)
        uncached_refs = [(index, bibliography[index]) for index in uncached_indices if index not in repeats]
        if checker.enable_parallel and len(uncached_refs) > 1:
            with ThreadPoolExecutor(max_workers=checker.max_workers, thread_name_prefix='BulkReference') as executor:
                future_map = {
                    executor.submit(_verify_ref, paper, ref): idx
                    for idx, ref in uncached_refs
                }
                stopped = False
                for finished, future in enumerate(as_completed(future_map), 1):
                    idx = future_map[future]
                    try:
                        fresh_results[idx] = future.result()
                        if on_checked is not None:
                            on_checked(finished)
                    except RunStopped:
                        stopped = True
                    except Exception as exc:
                        logger.error('Reference %d verification failed: %s', idx, exc)
                        _record_bulk_crash(exc, 'reference_verification')
                        fresh_results[idx] = ([{'error_type': 'processing_failed', 'error_details': f'Internal error: {exc}'}], None, None)
                if stopped:
                    raise RunStopped
        else:
            for finished, (idx, ref) in enumerate(uncached_refs, 1):
                fresh_results[idx] = _verify_ref(paper, ref)
                if on_checked is not None:
                    on_checked(finished)

        # Store fresh results in cache
        if verification_cache is not None:
            for idx, ref in uncached_refs:
                if idx in fresh_results:
                    verification_cache.put(ref, fresh_results[idx])
        for idx in repeats:
            cached = verification_cache.get(bibliography[idx])
            if cached is not None:
                cached_results[idx] = cached
                _count_checked(checker, 1, looked_up=False)
            else:
                fresh_results[idx] = _verify_ref(paper, bibliography[idx])

    # Merge cached + fresh in original order
    ordered_results = []
    for index in range(len(bibliography)):
        if index in cached_results:
            ordered_results.append(cached_results[index])
        else:
            ordered_results.append(fresh_results[index])

    ordered_results = [(with_repeat_note(errors, reference), url, data)
                       for reference, (errors, url, data) in zip(bibliography, ordered_results)]

    # Every reference with its result (verified ones included) for exports that
    # need a full denominator; the error dataset only keeps problem references.
    checker._last_reference_results = [
        (reference, result, index in cached_results)
        for index, (reference, result) in enumerate(zip(bibliography, ordered_results))
    ]

    for reference, result in zip(bibliography, ordered_results):
        errors, reference_url, verified_data = result
        _record_reference_result_silent(
            checker,
            paper,
            reference,
            errors,
            reference_url,
            paper_errors,
            debug_mode,
            verified_data=verified_data,
        )


def _record_reference_result_silent(
    checker: Any,
    paper: Any,
    reference: Dict[str, Any],
    errors: Optional[List[Dict[str, Any]]],
    reference_url: Optional[str],
    paper_errors: List[Dict[str, Any]],
    debug_mode: bool,
    verified_data: Optional[Dict[str, Any]] = None,
) -> None:
    if not errors:
        return

    has_unverified_error = any(
        error.get('error_type') == 'unverified'
        or error.get('warning_type') == 'unverified'
        or error.get('info_type') == 'unverified'
        for error in errors
    )
    if has_unverified_error:
        checker.total_unverified_refs += 1

    checker.add_error_to_dataset(paper, reference, errors, reference_url, verified_data)
    paper_errors.extend(errors)
    from refchecker.core.hallucination_policy import count_raw_errors
    ec, wc, ic = count_raw_errors(errors)
    checker.total_errors_found += ec
    checker.total_warnings_found += wc
    checker.total_info_found += ic


def _submit_hallucination_assessments_async(
    checker: Any,
    hallucination_pool: AsyncHallucinationPool,
) -> List[tuple]:
    """Submit hallucination checks without blocking.

    Runs the same deterministic pre-screening as the former
    ``_apply_batched_hallucination_assessments``.  Deterministic verdicts are
    applied immediately to the error-entry dicts.  Entries that need an LLM
    call are submitted to *hallucination_pool* and the (error_entry, future)
    pairs are returned so the caller can collect them later.
    """
    llm_verifier = checker.report_builder.llm_verifier
    pending: List[tuple] = []

    for error_entry in checker.errors:
        reference = error_entry.get('original_reference') or {}
        raw_errors = error_entry.get('_original_errors') or []
        verified_url = error_entry.get('ref_verified_url', '')
        filtered = build_hallucination_error_entry(raw_errors, reference, verified_url=verified_url)
        if filtered is None:
            continue

        outcome, assessment = pre_screen_hallucination(filtered)
        if outcome == 'resolved':
            if (
                should_defer_likely_to_llm(assessment, verified_url)
                and llm_verifier
                and (getattr(llm_verifier, 'available', False) or getattr(llm_verifier, 'cache_dir', None))
            ):
                # Defer to LLM instead of applying immediately
                future = hallucination_pool.submit(filtered, llm_verifier)
                pending.append((checker, error_entry, future))
                continue
            error_entry['hallucination_assessment'] = assessment
            continue
        if outcome == 'skip':
            continue

        # 'needs_llm' — submit to pool
        if not llm_verifier:
            continue
        if not getattr(llm_verifier, 'available', False) and not getattr(llm_verifier, 'cache_dir', None):
            continue

        future = hallucination_pool.submit(filtered, llm_verifier)
        pending.append((checker, error_entry, future))

    return pending


def _await_assessment(future: Any, give_up: Callable[[], bool], limit: float = 120) -> Any:
    waited_from = time.monotonic()
    while True:
        try:
            return future.result(timeout=0.5)
        except FutureTimeoutError:
            if future.done():
                return future.result()
            if give_up():
                raise RunStopped from None
            if time.monotonic() - waited_from >= limit:
                raise


def _finalize_hallucination_on_result(
    result: BulkPaperResult,
    pending_tasks: List[tuple],
    give_up: Callable[[], bool] = lambda: False,
) -> None:
    """Wait for pending hallucination futures and apply results to a BulkPaperResult.

    Adjusts unverified counts for UNLIKELY verdicts and removes
    URL-verified UNLIKELY entries, matching the CLI single-paper behaviour.
    Raises :class:`RunStopped` when *give_up* turns true while an answer is awaited.
    """
    # Collect LLM results
    for checker, error_entry, future in pending_tasks:
        try:
            assessment = _await_assessment(future, give_up)
            if assessment:
                reference = error_entry.get('original_reference') or {}
                raw_errors = error_entry.get('_original_errors') or []
                has_unverified = any((e.get('error_type') or '') == 'unverified' for e in raw_errors)
                applied = apply_hallucination_verdict(
                    {'status': 'unverified' if has_unverified else 'error', 'errors': raw_errors, '_raw_errors': raw_errors},
                    assessment,
                    reference=reference,
                    standard_refchecker=lambda found_ref, checker=checker: checker.verify_reference_standard(None, found_ref),
                    llm_client=getattr(checker.report_builder, 'llm_verifier', None) if hasattr(checker, 'report_builder') else None,
                )
                error_entry['hallucination_assessment'] = applied.get('hallucination_assessment', assessment)
                if applied.get('matched_database'):
                    error_entry['matched_database'] = applied['matched_database']
                authoritative_urls = applied.get('authoritative_urls') or []
                if authoritative_urls:
                    error_entry['ref_verified_url'] = authoritative_urls[0].get('url', error_entry.get('ref_verified_url', ''))
                if (
                    has_unverified
                    and applied.get('status') == 'verified'
                    and not applied.get('errors')
                    and not applied.get('warnings')
                ):
                    error_entry['_resolved_unverified_by_hallucination'] = True
        except RunStopped:
            raise
        except Exception as exc:
            logger.warning('Hallucination check failed for %s: %s',
                           error_entry.get('ref_title', '?')[:60], exc)

    # Adjust unverified count for UNLIKELY verdicts
    for entry in result.errors:
        assessment = entry.get('hallucination_assessment') or {}
        if assessment.get('verdict') != 'UNLIKELY':
            continue
        raw_errors = entry.get('_original_errors') or []
        has_unverified = any(
            e.get('error_type') == 'unverified'
            or e.get('warning_type') == 'unverified'
            or e.get('info_type') == 'unverified'
            for e in raw_errors
        ) or entry.get('_resolved_unverified_by_hallucination')
        if has_unverified and result.total_unverified_refs > 0:
            result.total_unverified_refs -= 1

    # Remove entries whose only issue was an unverified result resolved by the
    # shared hallucination policy. Bulk output only lists problematic refs, so
    # keeping these entries would print both a verified URL and "Could not verify".
    to_remove = []
    for i, entry in enumerate(result.errors):
        assessment = entry.get('hallucination_assessment') or {}
        if assessment.get('verdict') != 'UNLIKELY':
            continue
        raw_errors = entry.get('_original_errors') or []
        has_unverified = any(
            (e.get('error_type') or '') == 'unverified'
            for e in raw_errors
        )
        has_url_references = any(
            'url references paper' in (e.get('error_details') or '').lower()
            for e in raw_errors
        )
        if entry.get('_resolved_unverified_by_hallucination') or (has_unverified and has_url_references):
            to_remove.append(i)
    for i in reversed(to_remove):
        result.errors.pop(i)


def _finish_interrupted_bulk_run(root_checker: Any, result_map: Dict[int, BulkPaperResult], total: int,
                                 checkpoint_path: Optional[str]) -> None:
    """After Ctrl-C: write what is finished, say how to go on, and end the run.

    The workers are daemon threads, so papers in progress are dropped. What was
    looked up for them is in the journal.
    """
    _apply_bulk_results(root_checker, [result_map[index] for index in sorted(result_map)])
    _print_bulk_final_summary(root_checker, progress_only=bool(getattr(getattr(root_checker, 'research_run', None), 'progress_only', False)))
    root_checker.write_all_errors_to_file()
    root_checker.write_structured_report()
    _safe_print(f'\nInterrupted after {len(result_map)} of {total} papers.'
                + (' Run the same command again to check the rest.' if checkpoint_path else ''))
    raise KeyboardInterrupt


def _apply_bulk_results(root_checker: Any, results: Sequence[BulkPaperResult]) -> None:
    root_checker.total_papers_processed = len(results)
    root_checker.failed_papers = sum(1 for result in results if result.fatal_error)
    root_checker.total_references_processed = sum(result.references_processed for result in results)
    root_checker.total_errors_found = sum(result.total_errors_found for result in results)
    root_checker.total_warnings_found = sum(result.total_warnings_found for result in results)
    root_checker.total_info_found = sum(result.total_info_found for result in results)
    root_checker.total_unverified_refs = sum(result.total_unverified_refs for result in results)
    root_checker.total_arxiv_refs = sum(result.total_arxiv_refs for result in results)
    root_checker.total_non_arxiv_refs = sum(result.total_non_arxiv_refs for result in results)
    root_checker.total_other_refs = sum(result.total_other_refs for result in results)
    root_checker.papers_with_errors = sum(result.papers_with_errors for result in results)
    root_checker.papers_with_warnings = sum(result.papers_with_warnings for result in results)
    root_checker.papers_with_info = sum(result.papers_with_info for result in results)
    root_checker.used_regex_extraction = any(result.used_regex_extraction for result in results)
    root_checker.used_unreliable_extraction = any(result.used_unreliable_extraction for result in results)
    root_checker.errors = []
    for result in results:
        root_checker.errors.extend(result.errors)
    root_checker.extraction_failures = [
        entry for entry in root_checker.errors if is_extraction_failure_record(entry)
    ]
    root_checker.incomplete_extractions = [
        {'source': result.input_spec, 'problems': list(result.extraction_problems)}
        for result in results if result.extraction_problems
    ]
    root_checker.ai_check_results = [result.ai_checks for result in results if result.ai_checks]
    root_checker.single_paper_mode = False
    root_checker.current_paper_info = None
    root_checker.fatal_error = False


def _print_bulk_final_summary(checker: Any, progress_only: bool = False) -> None:
    if checker.debug_mode or checker.fatal_error:
        return
    if progress_only:
        run = checker.research_run
        files = [checker.verification_output_file, checker.report_file, run.export and f'{run.export.prefix}.*']
        _safe_print('RUN STOPPED' if getattr(checker, 'interrupted', False) else 'RUN FINISHED')
        _safe_print(f'Papers processed: {checker.total_papers_processed}')
        _safe_print(f'Papers that failed or gave no references: {checker.failed_papers}')
        _safe_print(f'References processed: {checker.total_references_processed}')
        _safe_print(f'Findings are not shown (--progress-only). They are in: {", ".join(name for name in files if name)}')
        return

    payload = checker._build_structured_report_payload()
    flagged_count = payload['summary'].get('flagged_records', 0)
    _safe_print(f"\n" + '=' * 60)
    _safe_print('SUMMARY OF AN INTERRUPTED RUN' if getattr(checker, 'interrupted', False) else 'FINAL SUMMARY')
    _safe_print('=' * 60)
    _safe_print(f'📄 Total papers processed: {checker.total_papers_processed}')
    _safe_print(f'Total references processed: {checker.total_references_processed}')
    _safe_print(f'❌ Papers with errors:   {checker.papers_with_errors}')
    _safe_print(f'         Total errors:   {checker.total_errors_found}')
    _safe_print(f'⚠️  Papers with warnings: {checker.papers_with_warnings}')
    _safe_print(f'         Total warnings: {checker.total_warnings_found}')
    _safe_print(f'ℹ️  Papers with information: {checker.papers_with_info}')
    _safe_print(f'         Total information: {checker.total_info_found}')
    total_unverified = max(checker.total_unverified_refs, flagged_count)
    _safe_print(f'❓ Total unverified: {total_unverified}')
    if flagged_count > 0:
        _safe_print(f'🚩 Total likely hallucinated: {flagged_count}')
    if checker.used_unreliable_extraction and checker.total_errors_found > 5:
        _safe_print(f'\nResults might be affected by incorrect reference extraction. Consider using LLM extraction.')
