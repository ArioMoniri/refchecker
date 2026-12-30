"""Research runs and benchmarks for the web UI and desktop app.

This module is I/O only: it stores each run in its own folder under the
app's data directory and calls the shared core for everything else
(``refchecker.core.research_cli`` / ``research_export`` / ``validation`` /
``benchmark``), exactly as the CLI does, so the same input gives the same
rows and summaries on every path.

Layout::

    <data dir>/research_runs/<owner>/<run_id>/
        meta.json                 run record (owner, kind, status, options, progress)
        papers.txt | papers.csv   research: the paper list as submitted
        run.references.csv ...    research: the export (PREFIX = run)
        benchmark.<csv|jsonl|json> benchmark: the labelled file
        run.results.jsonl         benchmark: per-reference results (resumable)
        run.summary.json          both: summary

File names are chosen here, never from user input; a run id must be a
32-character hex string and an owner folder is derived from the user id, so
a request cannot reach outside its own run folder.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import threading
import time
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable, Dict, List, Optional, Sequence

KIND_RESEARCH = 'research'
KIND_BENCHMARK = 'benchmark'
KINDS = (KIND_RESEARCH, KIND_BENCHMARK)

STATUS_DRAFT = 'draft'          # created, not started yet
STATUS_QUEUED = 'queued'
STATUS_RUNNING = 'running'
STATUS_COMPLETED = 'completed'
STATUS_CANCELLED = 'cancelled'
STATUS_FAILED = 'failed'
STATUS_INTERRUPTED = 'interrupted'  # the server stopped while it was running
ACTIVE_STATUSES = (STATUS_QUEUED, STATUS_RUNNING)

EXPORT_PREFIX = 'run'
_RUN_ID_RE = re.compile(r'^[0-9a-f]{32}$')

PAPER_LIST_EXTENSIONS = ('.txt', '.csv', '.tsv')
BENCHMARK_EXTENSIONS = ('.csv', '.jsonl', '.ndjson', '.json')

#: Download name -> (file suffix after the prefix, media type). The research
#: export, validation and benchmark files a user may fetch; nothing else.
RESEARCH_FILES: Dict[str, tuple] = {
    'references.csv': ('.references.csv', 'text/csv'),
    'references.jsonl': ('.references.jsonl', 'application/x-ndjson'),
    'papers.csv': ('.papers.csv', 'text/csv'),
    'summary.json': ('.summary.json', 'application/json'),
    'summary.csv': ('.summary.csv', 'text/csv'),
    'journals.csv': ('.journals.csv', 'text/csv'),
    'manifest.json': ('.manifest.json', 'application/json'),
    'validation_sheet.csv': ('.validation_sheet.csv', 'text/csv'),
    'validation_key.json': ('.validation_key.json', 'application/json'),
    'validation_result.json': ('.validation_result.json', 'application/json'),
}
BENCHMARK_FILES: Dict[str, tuple] = {
    'results.jsonl': ('.results.jsonl', 'application/x-ndjson'),
    'summary.json': ('.summary.json', 'application/json'),
}

FLAG_NOTE = ('Flags are candidates for manual review, not findings. A reference the tool could not '
             'verify may still exist; confirm each one by hand before reporting it.')


# ---------------------------------------------------------------------------
# Storage
# ---------------------------------------------------------------------------

def runs_root() -> Path:
    from .database import get_data_dir
    root = get_data_dir() / 'research_runs'
    root.mkdir(parents=True, exist_ok=True)
    return root


def owner_key(user_id: Optional[int]) -> str:
    """Folder name for a user's runs (``local`` in single-user mode)."""
    if user_id is None:
        return 'local'
    return f'u{int(user_id)}'


def valid_run_id(run_id: str) -> bool:
    return bool(run_id) and bool(_RUN_ID_RE.match(run_id))


def run_dir(user_id: Optional[int], run_id: str) -> Path:
    if not valid_run_id(run_id):
        raise ValueError('invalid run id')
    return runs_root() / owner_key(user_id) / run_id


def _write_json_atomic(path: Path, payload: Dict[str, Any]) -> None:
    tmp = path.with_name(path.name + f'.{uuid.uuid4().hex[:6]}.tmp')
    with open(tmp, 'w', encoding='utf-8') as handle:
        json.dump(payload, handle, indent=2, ensure_ascii=False, default=str)
        handle.write('\n')
    os.replace(tmp, path)


_META_LOCK = threading.Lock()


def read_meta(directory: Path) -> Optional[Dict[str, Any]]:
    path = directory / 'meta.json'
    if not path.is_file():
        return None
    try:
        with open(path, 'r', encoding='utf-8') as handle:
            return json.load(handle)
    except (OSError, json.JSONDecodeError):
        return None


def write_meta(directory: Path, meta: Dict[str, Any]) -> None:
    with _META_LOCK:
        meta['updated_at'] = time.time()
        _write_json_atomic(directory / 'meta.json', meta)


def update_meta(directory: Path, **changes: Any) -> Dict[str, Any]:
    with _META_LOCK:
        meta = read_meta(directory) or {}
        meta.update(changes)
        meta['updated_at'] = time.time()
        _write_json_atomic(directory / 'meta.json', meta)
        return meta


def create_run(user_id: Optional[int], kind: str, label: str, options: Dict[str, Any]) -> tuple:
    """Create an empty run folder and its record. Returns ``(run_id, directory, meta)``."""
    if kind not in KINDS:
        raise ValueError(f'unknown run kind {kind!r}')
    run_id = uuid.uuid4().hex
    directory = run_dir(user_id, run_id)
    directory.mkdir(parents=True, exist_ok=False)
    meta = {
        'run_id': run_id,
        'kind': kind,
        'user_id': user_id,
        'label': (label or '').strip()[:200] or (f'{kind.title()} run'),
        'status': STATUS_DRAFT,
        'created_at': time.time(),
        'options': options,
        'progress': {},
        'error': None,
        'exit_code': None,
    }
    write_meta(directory, meta)
    return run_id, directory, meta


def get_run(user_id: Optional[int], run_id: str) -> Optional[tuple]:
    """``(directory, meta)`` for a run the user owns, else None."""
    if not valid_run_id(run_id):
        return None
    directory = run_dir(user_id, run_id)
    meta = read_meta(directory)
    if not meta or meta.get('run_id') != run_id or meta.get('user_id') != user_id:
        return None
    return directory, meta


def list_runs(user_id: Optional[int], kind: Optional[str] = None) -> List[Dict[str, Any]]:
    base = runs_root() / owner_key(user_id)
    if not base.is_dir():
        return []
    runs = []
    for entry in base.iterdir():
        if not entry.is_dir() or not valid_run_id(entry.name):
            continue
        meta = read_meta(entry)
        if not meta or meta.get('user_id') != user_id:
            continue
        if kind and meta.get('kind') != kind:
            continue
        runs.append(meta)
    runs.sort(key=lambda meta: meta.get('created_at') or 0, reverse=True)
    return runs


def delete_run(directory: Path) -> None:
    shutil.rmtree(directory, ignore_errors=True)


def reconcile_status(directory: Path, meta: Dict[str, Any], active_ids: Sequence[str]) -> Dict[str, Any]:
    """A run recorded as running that no task owns was cut off by a restart."""
    if meta.get('status') in ACTIVE_STATUSES and meta.get('run_id') not in set(active_ids):
        meta = update_meta(directory, status=STATUS_INTERRUPTED,
                           error=meta.get('error') or 'The server stopped while this run was in progress. '
                                                      'Resume it to continue where it left off.')
    return meta


def file_table(kind: str) -> Dict[str, tuple]:
    return RESEARCH_FILES if kind == KIND_RESEARCH else BENCHMARK_FILES


def available_files(directory: Path, kind: str) -> List[Dict[str, Any]]:
    files = []
    for name, (suffix, _media) in file_table(kind).items():
        path = directory / (EXPORT_PREFIX + suffix)
        if path.is_file():
            files.append({'name': name, 'size': path.stat().st_size})
    return files


def file_path(directory: Path, kind: str, name: str) -> Optional[tuple]:
    """``(path, media_type)`` for an allowed download name, else None."""
    entry = file_table(kind).get(name)
    if not entry:
        return None
    suffix, media = entry
    path = directory / (EXPORT_PREFIX + suffix)
    if not path.is_file():
        return None
    return path, media


def load_json(path: Path) -> Optional[Dict[str, Any]]:
    if not path.is_file():
        return None
    try:
        with open(path, 'r', encoding='utf-8') as handle:
            return json.load(handle)
    except (OSError, json.JSONDecodeError):
        return None


def public_run(directory: Path, meta: Dict[str, Any], show_findings: bool = False) -> Dict[str, Any]:
    """The run record as returned to its owner (no credentials are ever stored).

    A run with ``progress_only`` (``--progress-only``) leaves out the counts of
    what was found, unless the owner asks for them with *show_findings*.
    """
    kind = meta.get('kind')
    payload = {key: meta.get(key) for key in (
        'run_id', 'kind', 'label', 'status', 'created_at', 'updated_at', 'started_at', 'finished_at',
        'options', 'progress', 'error', 'exit_code', 'total_papers', 'total_items', 'inspection',
        'command_line', 'validation',
    )}
    payload['session_id'] = meta.get('run_id')
    payload['files'] = available_files(directory, kind)
    payload['summary'] = load_json(directory / (EXPORT_PREFIX + '.summary.json'))
    if kind == KIND_RESEARCH:
        payload['validation_result'] = load_json(directory / (EXPORT_PREFIX + '.validation_result.json'))
        payload['note'] = FLAG_NOTE
        payload['findings_hidden'] = bool((meta.get('options') or {}).get('progress_only')) and not show_findings
        if payload['findings_hidden']:
            payload['summary'] = payload['validation_result'] = None
            if payload.get('validation'):
                # How many references of a stratum exist is a finding; how many were drawn is not.
                validation = dict(payload['validation'])
                validation['frame'] = {'sampled': (validation.get('frame') or {}).get('sampled')}
                payload['validation'] = validation
    return payload


# ---------------------------------------------------------------------------
# Research runs (shared core: refchecker.core.research_cli)
# ---------------------------------------------------------------------------

def research_args(directory: Path, options: Dict[str, Any], *, contact_email: Optional[str] = None,
                  ncbi_api_key: Optional[str] = None, semantic_scholar_api_key: Optional[str] = None,
                  llm_provider: Optional[str] = None, llm_model: Optional[str] = None,
                  hallucination_provider: Optional[str] = None, hallucination_model: Optional[str] = None,
                  retry_failed: Any = None,
                  retry_indeterminate: Optional[bool] = None) -> SimpleNamespace:
    """A namespace with the CLI's attribute names, so the shared helpers take it as-is."""
    from refchecker.core.research_export import normalize_retry_failed
    return SimpleNamespace(
        paper_list=str(directory / options['paper_list_name']),
        paper=None,
        openreview=None,
        research_export=str(directory / EXPORT_PREFIX),
        no_llm=bool(options.get('no_llm')),
        structured_sources=options.get('structured_sources'),
        extra_sources=options.get('extra_sources') or None,
        not_found_min_sources=int(options.get('not_found_min_sources') or 0),
        not_found_sources=options.get('not_found_sources') or None,
        retry_failed=normalize_retry_failed(options.get('retry_failed') if retry_failed is None else retry_failed),
        retry_indeterminate=bool(options.get('retry_indeterminate') if retry_indeterminate is None
                                 else retry_indeterminate),
        retry_sources=options.get('retry_sources') or None,
        s2_rps=options.get('s2_rps'),
        s2_max_attempts=options.get('s2_max_attempts'),
        progress_only=bool(options.get('progress_only')),
        sample=options.get('sample'),
        sample_stratify_by=options.get('sample_stratify_by') or None,
        seed=int(options.get('seed') or 0),
        validation_sample=None,
        validation_flagged_fraction=0.5,
        validation_score=None,
        contact_email=contact_email or None,
        ncbi_api_key=ncbi_api_key or None,
        semantic_scholar_api_key=semantic_scholar_api_key or None,
        llm_provider=llm_provider,
        llm_model=llm_model,
        hallucination_provider=hallucination_provider,
        hallucination_model=hallucination_model,
        max_workers=6,
        disable_parallel=False,
        cache=None,
        database_dir=None,
        report_file=None,
        report_format=None,
        debug=False,
        update_databases=False,
    )


def prepare_research(args: SimpleNamespace) -> tuple:
    """Validate options and load the paper list (no network). Returns ``(specs, strata)``.

    Raises ``ValueError`` with a user-facing message.
    """
    from refchecker.core.research_cli import prepare_research_inputs, validate_research_args

    error = validate_research_args(args)
    if error:
        raise ValueError(error)
    return prepare_research_inputs(args, allow_local=False)


def execute_research(
    directory: Path,
    args: SimpleNamespace,
    specs: Sequence[str],
    strata: Dict[str, Dict[str, str]],
    llm_config: Optional[Dict[str, Any]],
    checker_factory: Callable[[Optional[Dict[str, Any]]], Any],
    *,
    progress: Optional[Callable[[Dict[str, Any]], None]] = None,
    should_stop: Optional[Callable[[], bool]] = None,
) -> int:
    """Run a research job through the shared core. Blocking; call from a worker thread."""
    from refchecker.core.research_cli import build_research_run, research_command_line, run_research

    checker = checker_factory(llm_config)
    if getattr(checker, 'fatal_error', False):
        raise RuntimeError(getattr(checker, 'fatal_error_message', None) or 'The checker could not start')
    research_run = build_research_run(
        args, specs, strata, llm_config,
        command_line=research_command_line(args),
        progress_callback=progress,
        should_stop=should_stop,
        embedded=True,
    )
    code = run_research(checker, args, research_run, specs)
    return int(code if code is not None else 0)


def write_validation_sample(directory: Path, n: int, seed: int, flagged_fraction: float,
                            strata: Optional[str] = None, by: Optional[str] = None,
                            mask_citing_paper: bool = False) -> Dict[str, Any]:
    from refchecker.core.research_cli import write_validation_sample_for_export
    from refchecker.core.research_export import ResearchExport

    result = write_validation_sample_for_export(
        ResearchExport(str(directory / EXPORT_PREFIX)), n, seed=seed, flagged_fraction=flagged_fraction,
        strata=strata, by=by, mask_citing_paper=mask_citing_paper,
    )
    return {'frame': result['frame'], 'sheet': 'validation_sheet.csv', 'key': 'validation_key.json'}


def score_validation(key_path: str, sheet_paths: Sequence[str], output_path: Optional[str] = None) -> Dict[str, Any]:
    from refchecker.core.research_cli import score_validation_files

    result, _path = score_validation_files(key_path, sheet_paths, output_path=output_path)
    return result


# ---------------------------------------------------------------------------
# Benchmarks (shared core: refchecker.core.benchmark)
# ---------------------------------------------------------------------------

def benchmark_input_path(directory: Path, meta: Dict[str, Any]) -> Path:
    return directory / meta['options']['input_name']


def inspect_benchmark(path: Path) -> Dict[str, Any]:
    from refchecker.core.benchmark import inspect_benchmark as _inspect

    return _inspect(str(path))


def execute_benchmark(
    directory: Path,
    meta: Dict[str, Any],
    llm_config: Optional[Dict[str, Any]],
    checker_factory: Callable[[Optional[Dict[str, Any]]], Any],
    *,
    progress: Optional[Callable[[int, int, Any], None]] = None,
    should_stop: Optional[Callable[[], bool]] = None,
    on_loaded: Optional[Callable[[list], None]] = None,
) -> Dict[str, Any]:
    """Run a benchmark through the shared core. Blocking; call from a worker thread."""
    from refchecker.core.benchmark import run_benchmark_file

    options = meta['options']
    checker = checker_factory(llm_config)
    if getattr(checker, 'fatal_error', False):
        raise RuntimeError(getattr(checker, 'fatal_error_message', None) or 'The checker could not start')
    _items, _outcomes, summary = run_benchmark_file(
        checker, str(benchmark_input_path(directory, meta)),
        label_column=options.get('label_column') or None,
        text_column=options.get('text_column') or None,
        group_column=options.get('group_column') or None,
        fabricated_values=options.get('fabricated_values') or None,
        sample_size=options.get('sample') or None,
        seed=int(options.get('seed') or 0),
        max_failed_sources=int(options.get('max_failed_sources') or 0),
        output_prefix=str(directory / EXPORT_PREFIX),
        progress=progress,
        max_workers=6,
        should_stop=should_stop,
        on_loaded=on_loaded,
    )
    return summary
