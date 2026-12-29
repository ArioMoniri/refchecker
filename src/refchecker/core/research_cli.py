"""Glue between parsed CLI arguments and the research-scale core.

Kept out of ``refchecker.py`` so the argument handling there stays thin and
the same functions can be reused by other entry points (bulk scripts, a
future WebUI export) without importing the CLI.

Exit codes are defined once, in ``refchecker.utils.extraction_status``:
0 ok, 1 error, 2 some papers failed (research-export runs), 3 no paper yielded
references, 4 stopped by SIGTERM or --max-runtime, 130 interrupted.
"""

from __future__ import annotations

import json
import os
import sys
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from refchecker.checkers.extra_sources import parse_extra_sources
from refchecker.utils.source_trace import parse_source_list
from refchecker.core import corpus
from refchecker.core.research_export import ResearchExport, ResearchRun, normalize_retry_failed
from refchecker.core import validation
from refchecker.utils import semantic_scholar_http
from refchecker.utils.cli_support import print_error

from refchecker.utils.extraction_status import (
    EXIT_CODE_ERROR as EXIT_ERROR,
    EXIT_CODE_EXTRACTION_FAILED as EXIT_ALL_FAILED,
    EXIT_CODE_OK as EXIT_OK,
    EXIT_CODE_PARTIAL_FAILURE as EXIT_PARTIAL,
)


_PRIVATE_OPTION_WORDS = ('key', 'token', 'secret', 'password', 'email')


def redact_command_line(argv: Sequence[str]) -> List[str]:
    """Copy of *argv* with the values of credential and contact options masked.

    The manifest is meant to be published with results, so it must not carry
    API keys or a personal e-mail address.
    """
    redacted: List[str] = []
    mask_next = False
    for token in argv:
        if mask_next:
            redacted.append('<redacted>')
            mask_next = False
            continue
        if token.startswith('--'):
            name, has_value, _value = token.partition('=')
            if any(word in name.lower() for word in _PRIVATE_OPTION_WORDS):
                if has_value:
                    redacted.append(f'{name}=<redacted>')
                else:
                    redacted.append(token)
                    mask_next = True
                continue
        redacted.append(token)
    return redacted


def validate_research_args(args: Any) -> Optional[str]:
    """Return an error message for inconsistent research options, else None."""
    if getattr(args, 'no_llm', False) and (getattr(args, 'llm_provider', None) or getattr(args, 'hallucination_provider', None)):
        return '--no-llm cannot be combined with --llm-provider or --hallucination-provider'
    try:
        corpus.parse_structured_sources(getattr(args, 'structured_sources', None))
    except ValueError as exc:
        return str(exc)
    try:
        parse_extra_sources(getattr(args, 'extra_sources', None))
    except ValueError as exc:
        return str(exc)
    if getattr(args, 'sample', None) is not None:
        if not getattr(args, 'paper_list', None):
            return '--sample requires --paper-list'
        if args.sample <= 0:
            return '--sample must be a positive integer'
    if getattr(args, 'sample_stratify_by', None) and getattr(args, 'sample', None) is None:
        return '--sample-stratify-by requires --sample'
    if getattr(args, 'validation_sample', None) is not None:
        if not getattr(args, 'research_export', None):
            return '--validation-sample requires --research-export PREFIX'
        if args.validation_sample <= 0:
            return '--validation-sample must be a positive integer'
    if getattr(args, 'retry_failed', False) and not getattr(args, 'research_export', None):
        return '--retry-failed requires --research-export PREFIX'
    if getattr(args, 'retry_indeterminate', False) and not getattr(args, 'research_export', None):
        return '--retry-indeterminate requires --research-export PREFIX'
    if getattr(args, 'validation_strata', None):
        try:
            validation.parse_strata(args.validation_strata)
        except ValueError as exc:
            return str(exc)
    if getattr(args, 'retry_sources', None):
        if not getattr(args, 'research_export', None):
            return '--retry-sources requires --research-export PREFIX'
        try:
            if not parse_source_list(args.retry_sources):
                return '--retry-sources needs at least one source name'
        except ValueError as exc:
            return str(exc).replace('--not-found-sources', '--retry-sources')
    try:
        semantic_scholar_http.validate_rps(getattr(args, 's2_rps', None))
        semantic_scholar_http.validate_max_attempts(getattr(args, 's2_max_attempts', None))
    except (TypeError, ValueError) as exc:
        message = str(exc)
        return message if message.startswith('--') else f'invalid Semantic Scholar rate option: {message}'
    if getattr(args, 'progress_only', False):
        if getattr(args, 'debug', False):
            return '--progress-only cannot be combined with --debug, which prints every result'
        if getattr(args, 'report_file', None) == '-':
            return '--progress-only cannot be combined with a report on stdout; give --report-file a path'
        if not any(getattr(args, name, None) for name in ('research_export', 'report_file', 'output_file')):
            return ('--progress-only prints no findings, so they would be lost: '
                    'add --research-export PREFIX, --report-file PATH or --output-file PATH')
        for check, output in (('check_claims', 'claims_output'), ('check_retractions', 'retractions_output')):
            if getattr(args, check, False) and not getattr(args, output, None):
                return (f"--progress-only prints no findings: with --{check.replace('_', '-')} "
                        f"add --{output.replace('_', '-')} PREFIX")
    if (getattr(args, 'not_found_min_sources', 0) or 0) < 0:
        return '--not-found-min-sources must be >= 0'
    if getattr(args, 'not_found_sources', None):
        try:
            names = parse_source_list(args.not_found_sources)
        except ValueError as exc:
            return str(exc)
        if names and not (getattr(args, 'not_found_min_sources', 0) or 0):
            return ('--not-found-sources only changes the relaxed rule: '
                    'use it with --not-found-min-sources K (K > 0)')
    score = getattr(args, 'validation_score', None)
    if score is not None and len(score) < 2:
        return '--validation-score needs the key file followed by at least one completed rater sheet'
    return None


def write_validation_sample_for_export(
    export: ResearchExport, n: int, seed: int = 0, flagged_fraction: float = 0.5,
    strata: Any = None, by: Optional[str] = None, mask_citing_paper: bool = False,
) -> Dict[str, Any]:
    """Draw the blinded rater sheet + key for a finished research export.

    Shared by ``--validation-sample`` and the web UI. Raises ``ValueError``
    when the export has no reference rows or the options are invalid.
    """
    _papers, rows = export.load()
    if not rows:
        raise ValueError(f'no reference rows found for {export.prefix} (run with --research-export first)')
    return validation.write_validation_sample(
        rows, export.prefix, int(n), seed=seed, flagged_fraction=float(flagged_fraction),
        strata=strata or None, by=(by or '').strip() or None, mask_citing_paper=bool(mask_citing_paper),
    )


def validation_result_path(key_path: str) -> str:
    """Where the score for *key_path* is written (``PREFIX.validation_result.json``)."""
    if key_path.endswith('.validation_key.json'):
        return key_path[:-len('.validation_key.json')] + '.validation_result.json'
    return os.path.splitext(key_path)[0] + '.validation_result.json'


def score_validation_files(key_path: str, sheet_paths: Sequence[str],
                           output_path: Optional[str] = None) -> Tuple[Dict[str, Any], str]:
    """Score completed rater sheets and write the result JSON. Shared by CLI and web UI."""
    result = validation.score_validation(key_path, sheet_paths)
    output_path = output_path or validation_result_path(key_path)
    with open(output_path, 'w', encoding='utf-8') as handle:
        json.dump(result, handle, indent=2, ensure_ascii=False)
        handle.write('\n')
    return result, output_path


def _write_validation_sample(args: Any, export: ResearchExport) -> int:
    try:
        result = write_validation_sample_for_export(
            export, args.validation_sample, seed=args.seed, flagged_fraction=args.validation_flagged_fraction,
            strata=getattr(args, 'validation_strata', None), by=getattr(args, 'validation_by', None),
            mask_citing_paper=bool(getattr(args, 'validation_mask_citing_paper', False)),
        )
    except ValueError as exc:
        print_error(exc)
        return EXIT_ERROR
    frame = result['frame']
    if getattr(args, 'progress_only', False):
        pass  # how many references are flagged is a finding
    elif 'excluded_indeterminate_or_unchecked' in frame:
        print(
            f"Validation sample: {frame['sampled'][validation.STRATUM_FLAGGED]} flagged + "
            f"{frame['sampled'][validation.STRATUM_UNFLAGGED]} unflagged references "
            f"(population {frame['population'][validation.STRATUM_FLAGGED]} / "
            f"{frame['population'][validation.STRATUM_UNFLAGGED]}; "
            f"{frame['excluded_indeterminate_or_unchecked']} indeterminate or unchecked excluded)"
        )
    else:
        parts = ', '.join(f"{name} {frame['sampled'][name]}/{frame['population'][name]}" for name in frame['strata'])
        print(f"Validation sample (sampled/population): {parts}; {frame['excluded_outside_strata']} outside the strata"
              + (f"; cells by {frame['by']}" if frame.get('by') else ''))
    print(f"  Rater sheet (blinded): {result['sheet']}")
    print(f"  Key (keep from raters): {result['key']}")
    return EXIT_OK


def run_validation_only(args: Any) -> Optional[int]:
    """Handle modes that need no paper input. Returns an exit code or None."""
    score = getattr(args, 'validation_score', None)
    if score:
        key_path, sheet_paths = score[0], score[1:]
        try:
            result, output_path = score_validation_files(key_path, sheet_paths)
        except (OSError, ValueError) as exc:
            print_error(exc)
            return EXIT_ERROR
        for line in validation.format_score(result):
            print(line)
        print(f'  Written: {output_path}')
        return EXIT_OK

    has_input = any(getattr(args, name, None) for name in ('paper', 'paper_list', 'openreview'))
    if getattr(args, 'validation_sample', None) and getattr(args, 'research_export', None) and not has_input \
            and not getattr(args, 'update_databases', False):
        try:
            return _write_validation_sample(args, ResearchExport(args.research_export))
        except ValueError as exc:
            print_error(exc)
            return EXIT_ERROR
    return None


def prepare_research_inputs(args: Any, allow_local: bool = True) -> Tuple[List[str], Dict[str, Dict[str, str]]]:
    """Load, sample and expand ``--paper-list``.

    Returns ``(input_specs, strata)`` where *strata* maps each expanded spec
    to the extra CSV columns of its row (venue, year, ...).

    With ``allow_local=False`` (servers) every entry must be a remote
    identifier (URL, arXiv id, DOI, PMID, PMCID, OpenAlex id); local paths,
    directories and globs are rejected and the filesystem is never read.
    """
    entries = corpus.load_corpus_entries(args.paper_list)
    if not allow_local:
        bad = corpus.unsupported_remote_specs(entry.spec for entry in entries)
        if bad:
            shown = ', '.join(bad[:3]) + (f' (and {len(bad) - 3} more)' if len(bad) > 3 else '')
            raise ValueError(
                'Unsupported paper identifier(s): ' + shown + '. Use URLs, arXiv ids, DOIs, PMIDs, '
                'PMCIDs or OpenAlex ids (doi:..., pmid:..., pmcid:PMC..., openalex:W...).'
            )
    total = len(entries)
    if getattr(args, 'sample', None):
        entries = corpus.sample_entries(
            entries, args.sample, seed=args.seed, stratify_by=getattr(args, 'sample_stratify_by', None),
        )
        print(f'Sampled {len(entries)} of {total} papers (seed={args.seed}'
              + (f", stratified by {args.sample_stratify_by}" if getattr(args, 'sample_stratify_by', None) else '') + ')')
    specs: List[str] = []
    strata: Dict[str, Dict[str, str]] = {}
    for entry in entries:
        for spec in corpus.expand_input_specs([entry.spec], allow_local=allow_local):
            if spec not in strata:
                specs.append(spec)
                strata[spec] = dict(entry.metadata)
    if not specs:
        raise ValueError(f'No paper specifications found in {args.paper_list}')
    return specs, {spec: meta for spec, meta in strata.items() if meta}


def build_llm_config(
    *,
    no_llm: bool = False,
    provider: Optional[str] = None,
    model: Optional[str] = None,
    api_key: Optional[str] = None,
    endpoint: Optional[str] = None,
    hallucination_provider: Optional[str] = None,
    hallucination_model: Optional[str] = None,
    hallucination_api_key: Optional[str] = None,
    hallucination_endpoint: Optional[str] = None,
    parallel_chunks: Optional[bool] = None,
    max_chunk_workers: Optional[int] = None,
) -> Optional[Dict[str, Any]]:
    """The ``llm_config`` the shared checker takes, from already-resolved options.

    ``None`` means "no LLM override" (the checker's own config decides);
    ``{'disabled': True}`` is the deterministic ``--no-llm`` mode. Credentials
    are resolved by the caller (CLI prompt / env, or the web UI's per-user keys).
    """
    if no_llm:
        return {'disabled': True}
    if not provider and not hallucination_provider:
        return None
    config: Dict[str, Any] = {'provider': provider, 'model': model, 'api_key': api_key, 'endpoint': endpoint}
    if parallel_chunks is not None:
        config['parallel_chunks'] = bool(parallel_chunks)
    if max_chunk_workers is not None:
        config['max_chunk_workers'] = max_chunk_workers
    if hallucination_provider:
        config['hallucination_provider'] = hallucination_provider
        config['hallucination_model'] = hallucination_model
        config['hallucination_api_key'] = hallucination_api_key
        config['hallucination_endpoint'] = hallucination_endpoint
    elif hallucination_model:
        config['hallucination_model'] = hallucination_model
    return config


def research_command_line(args: Any) -> List[str]:
    """The equivalent ``academic-refchecker`` arguments for a research run (redacted).

    Lets a run started from another entry point (the web UI) be reproduced on
    the CLI; credentials are masked by :func:`redact_command_line`.
    """
    argv: List[str] = []
    if getattr(args, 'paper_list', None):
        argv += ['--paper-list', os.path.basename(args.paper_list)]
    if getattr(args, 'research_export', None):
        argv += ['--research-export', os.path.basename(args.research_export)]
    if getattr(args, 'no_llm', False):
        argv.append('--no-llm')
    if getattr(args, 'structured_sources', None) is not None:
        argv += ['--structured-sources', str(args.structured_sources)]
    if parse_extra_sources(getattr(args, 'extra_sources', None)):
        argv += ['--extra-sources', ','.join(parse_extra_sources(args.extra_sources))]
    if getattr(args, 'not_found_min_sources', 0):
        argv += ['--not-found-min-sources', str(args.not_found_min_sources)]
    if getattr(args, 'not_found_sources', None):
        argv += ['--not-found-sources', ','.join(parse_source_list(args.not_found_sources))]
    if getattr(args, 'retry_failed', False):
        mode = normalize_retry_failed(args.retry_failed)
        argv += ['--retry-failed'] + ([mode] if mode != 'all' else [])
    if getattr(args, 'retry_indeterminate', False) or getattr(args, 'retry_sources', None):
        argv.append('--retry-indeterminate')
    if getattr(args, 'retry_sources', None):
        argv += ['--retry-sources', ','.join(parse_source_list(args.retry_sources))]
    if getattr(args, 's2_rps', None) is not None:
        argv += ['--s2-rps', f'{float(args.s2_rps):g}']
    if getattr(args, 's2_max_attempts', None) is not None:
        argv += ['--s2-max-attempts', str(int(args.s2_max_attempts))]
    if getattr(args, 'sample', None):
        argv += ['--sample', str(args.sample)]
        if getattr(args, 'sample_stratify_by', None):
            argv += ['--sample-stratify-by', args.sample_stratify_by]
    if getattr(args, 'seed', None) is not None:
        argv += ['--seed', str(args.seed)]
    if getattr(args, 'llm_provider', None):
        argv += ['--llm-provider', args.llm_provider]
        if getattr(args, 'llm_model', None):
            argv += ['--llm-model', args.llm_model]
    if getattr(args, 'hallucination_provider', None):
        argv += ['--hallucination-provider', args.hallucination_provider]
        if getattr(args, 'hallucination_model', None):
            argv += ['--hallucination-model', args.hallucination_model]
    if getattr(args, 'progress_only', False):
        argv.append('--progress-only')
    if getattr(args, 'contact_email', None):
        argv += ['--contact-email', args.contact_email]
    if getattr(args, 'ncbi_api_key', None):
        argv += ['--ncbi-api-key', args.ncbi_api_key]
    return redact_command_line(argv)


def apply_s2_rate_options(args: Any) -> None:
    """Apply ``--s2-rps`` / ``--s2-max-attempts`` to the process-wide Semantic Scholar limiter.

    Shared by the CLI (every mode: single paper, bulk, research) and the web
    UI's research runs. Unset values fall back to the defaults (1 request/s
    with an API key, 0.5 without; 6 attempts) or ``REFCHECKER_S2_RPS`` /
    ``REFCHECKER_S2_MAX_ATTEMPTS``.
    """
    semantic_scholar_http.configure(
        rps=getattr(args, 's2_rps', None), max_attempts=getattr(args, 's2_max_attempts', None),
    )


def build_research_run(
    args: Any,
    input_specs: Optional[Sequence[str]],
    strata: Optional[Dict[str, Dict[str, str]]],
    llm_config: Optional[Dict[str, Any]],
    *,
    command_line: Optional[Sequence[str]] = None,
    progress_callback: Optional[Callable[[Dict[str, Any]], None]] = None,
    should_stop: Optional[Callable[[], bool]] = None,
    embedded: bool = False,
) -> Optional[ResearchRun]:
    """Create the research run for a bulk invocation, or None for the classic single-paper path.

    The CLI calls this with parsed arguments; the web UI calls it with a
    namespace carrying the same attribute names plus its progress / stop
    hooks (``embedded=True``: no stderr progress, logging left alone).
    """
    if input_specs is None:
        return None
    apply_s2_rate_options(args)
    contact_email = getattr(args, 'contact_email', None) or os.getenv('REFCHECKER_CONTACT_EMAIL') or None
    ncbi_api_key = getattr(args, 'ncbi_api_key', None) or os.getenv('NCBI_API_KEY') or None
    export_prefix = getattr(args, 'research_export', None)
    # Reference lists in the paper list itself. They are read here, on every
    # start, so that a resumed run sees an edited file.
    from refchecker.core.reference_lists import read_reference_lists
    list_path = getattr(args, 'paper_list', None) or getattr(args, 'paper', None)
    supplied = read_reference_lists(list_path) if list_path and os.path.isfile(list_path) else []
    config = {
        'paper_list': getattr(args, 'paper_list', None),
        'paper': getattr(args, 'paper', None),
        'openreview': getattr(args, 'openreview', None),
        'sample': getattr(args, 'sample', None),
        'sample_stratify_by': getattr(args, 'sample_stratify_by', None),
        'extra_sources': list(parse_extra_sources(getattr(args, 'extra_sources', None))),
        'max_workers': getattr(args, 'max_workers', None),
        'disable_parallel': getattr(args, 'disable_parallel', None),
        'cache_dir': getattr(args, 'cache', None),
        'database_dir': getattr(args, 'database_dir', None),
        'local_databases': {
            name: getattr(args, attr, None)
            for name, attr in (('s2', 's2_db'), ('openalex', 'openalex_db'), ('crossref', 'crossref_db'),
                               ('dblp', 'dblp_db'), ('acl', 'acl_db'))
            if getattr(args, attr, None)
        },
        'semantic_scholar_api_key': bool(getattr(args, 'semantic_scholar_api_key', None) or os.getenv('SEMANTIC_SCHOLAR_API_KEY')),
        # Effective Semantic Scholar pacing and retry budget (--s2-rps, --s2-max-attempts).
        'semantic_scholar_rate': semantic_scholar_http.describe(
            bool(getattr(args, 'semantic_scholar_api_key', None) or os.getenv('SEMANTIC_SCHOLAR_API_KEY'))),
        'contact_email_set': bool(contact_email),
        'ncbi_api_key_set': bool(ncbi_api_key),
        'llm': {key: value for key, value in (llm_config or {}).items()},
        'report_file': getattr(args, 'report_file', None),
        'report_format': getattr(args, 'report_format', None),
        'command_line': redact_command_line(list(command_line) if command_line is not None else sys.argv[1:]),
    }
    return ResearchRun(
        export_prefix=export_prefix,
        structured_sources=corpus.parse_structured_sources(getattr(args, 'structured_sources', None)),
        min_negative_sources=getattr(args, 'not_found_min_sources', 0) or 0,
        not_found_sources=parse_source_list(getattr(args, 'not_found_sources', None)),
        no_llm=bool(getattr(args, 'no_llm', False)),
        retry_failed=normalize_retry_failed(getattr(args, 'retry_failed', None)),
        retry_indeterminate=bool(getattr(args, 'retry_indeterminate', False) or getattr(args, 'retry_sources', None)),
        retry_sources=parse_source_list(getattr(args, 'retry_sources', None)),
        seed=getattr(args, 'seed', None),
        config=config,
        strata=strata or {},
        progress_stream=None if embedded else sys.stderr,
        progress_only=bool(getattr(args, 'progress_only', False)),
        progress_callback=progress_callback,
        should_stop=should_stop,
        contact_email=contact_email,
        ncbi_api_key=ncbi_api_key,
        embedded=embedded,
        supplied_lists={reference_list.spec: reference_list for reference_list in supplied},
    )


def run_research(checker: Any, args: Any, research_run: ResearchRun, input_specs: Sequence[str]) -> Optional[int]:
    """Run a research job on *checker* and return its exit code (see :func:`finish_research_run`).

    The one sequence shared by the CLI and the web UI: attach the run, check
    every paper through the shared bulk pipeline, then do the post-run steps
    (validation sample, exit code). A run stopped by its host returns 130, one
    stopped by SIGTERM or ``--max-runtime`` 4.
    """
    checker.research_run = research_run
    if parse_extra_sources(getattr(args, 'extra_sources', None)):
        checker.set_extra_sources(args.extra_sources)
    checker.run(debug_mode=bool(getattr(args, 'debug', False)), input_specs=list(input_specs))
    if research_run.cancelled:
        return research_run.stop_exit_code
    return finish_research_run(args, research_run)


def finish_research_run(args: Any, research_run: ResearchRun) -> Optional[int]:
    """Post-run steps and the process exit code for a research run."""
    if research_run.export is None:
        # Without an export the classic rule applies: non-zero only when no
        # paper yielded references. None lets the caller finish its own checks.
        return None
    exit_code = research_run.exit_code()
    if getattr(args, 'validation_sample', None):
        try:
            sample_code = _write_validation_sample(args, research_run.export)
        except ValueError as exc:
            print_error(exc)
            sample_code = EXIT_ERROR
        if sample_code != EXIT_OK and exit_code == EXIT_OK:
            exit_code = sample_code
    if exit_code in (EXIT_PARTIAL, EXIT_ALL_FAILED):
        scope = 'Some papers' if exit_code == EXIT_PARTIAL else 'All papers'
        print(f'{scope} failed or yielded no references; see '
              f'{research_run.export.papers_csv} (status, failure_reason). Exit code {exit_code}.')
    return exit_code
