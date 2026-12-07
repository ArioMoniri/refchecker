"""Glue between parsed CLI arguments and the research-scale core.

Kept out of ``refchecker.py`` so the argument handling there stays thin and
the same functions can be reused by other entry points (bulk scripts, a
future WebUI export) without importing the CLI.

Exit codes are defined once, in ``refchecker.utils.extraction_status``:
0 ok, 1 error, 2 some papers failed (research-export runs), 3 no paper yielded
references, 130 interrupted.
"""

from __future__ import annotations

import json
import os
import sys
from typing import Any, Dict, List, Optional, Sequence, Tuple

from refchecker.core import corpus
from refchecker.core.research_export import ResearchExport, ResearchRun
from refchecker.core import validation

from refchecker.utils.extraction_status import (
    EXIT_CODE_ERROR as EXIT_ERROR,
    EXIT_CODE_EXTRACTION_FAILED as EXIT_ALL_FAILED,
    EXIT_CODE_INTERRUPTED as EXIT_INTERRUPTED,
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
    if (getattr(args, 'not_found_min_sources', 0) or 0) < 0:
        return '--not-found-min-sources must be >= 0'
    score = getattr(args, 'validation_score', None)
    if score is not None and len(score) < 2:
        return '--validation-score needs the key file followed by at least one completed rater sheet'
    return None


def _write_validation_sample(args: Any, export: ResearchExport) -> int:
    _papers, rows = export.load()
    if not rows:
        print(f'Error: no reference rows found for {export.prefix} (run with --research-export first)')
        return EXIT_ERROR
    result = validation.write_validation_sample(
        rows, export.prefix, args.validation_sample, seed=args.seed,
        flagged_fraction=args.validation_flagged_fraction,
    )
    frame = result['frame']
    print(
        f"Validation sample: {frame['sampled'][validation.STRATUM_FLAGGED]} flagged + "
        f"{frame['sampled'][validation.STRATUM_UNFLAGGED]} unflagged references "
        f"(population {frame['population'][validation.STRATUM_FLAGGED]} / "
        f"{frame['population'][validation.STRATUM_UNFLAGGED]}; "
        f"{frame['excluded_indeterminate_or_unchecked']} indeterminate or unchecked excluded)"
    )
    print(f"  Rater sheet (blinded): {result['sheet']}")
    print(f"  Key (keep from raters): {result['key']}")
    return EXIT_OK


def run_validation_only(args: Any) -> Optional[int]:
    """Handle modes that need no paper input. Returns an exit code or None."""
    score = getattr(args, 'validation_score', None)
    if score:
        key_path, sheet_paths = score[0], score[1:]
        try:
            result = validation.score_validation(key_path, sheet_paths)
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            print(f'Error: {exc}')
            return EXIT_ERROR
        for line in validation.format_score(result):
            print(line)
        base = key_path[:-len('.validation_key.json')] if key_path.endswith('.validation_key.json') else os.path.splitext(key_path)[0]
        output_path = base + '.validation_result.json'
        with open(output_path, 'w', encoding='utf-8') as handle:
            json.dump(result, handle, indent=2, ensure_ascii=False)
            handle.write('\n')
        print(f'  Written: {output_path}')
        return EXIT_OK

    has_input = any(getattr(args, name, None) for name in ('paper', 'paper_list', 'openreview'))
    if getattr(args, 'validation_sample', None) and getattr(args, 'research_export', None) and not has_input \
            and not getattr(args, 'update_databases', False):
        try:
            return _write_validation_sample(args, ResearchExport(args.research_export))
        except ValueError as exc:
            print(f'Error: {exc}')
            return EXIT_ERROR
    return None


def prepare_research_inputs(args: Any) -> Tuple[List[str], Dict[str, Dict[str, str]]]:
    """Load, sample and expand ``--paper-list``.

    Returns ``(input_specs, strata)`` where *strata* maps each expanded spec
    to the extra CSV columns of its row (venue, year, ...).
    """
    entries = corpus.load_corpus_entries(args.paper_list)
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
        for spec in corpus.expand_input_specs([entry.spec]):
            if spec not in strata:
                specs.append(spec)
                strata[spec] = dict(entry.metadata)
    if not specs:
        raise ValueError(f'No paper specifications found in {args.paper_list}')
    return specs, {spec: meta for spec, meta in strata.items() if meta}


def build_research_run(
    args: Any,
    input_specs: Optional[Sequence[str]],
    strata: Optional[Dict[str, Dict[str, str]]],
    llm_config: Optional[Dict[str, Any]],
) -> Optional[ResearchRun]:
    """Create the research run for a bulk invocation, or None for the classic single-paper path."""
    if input_specs is None:
        return None
    export_prefix = getattr(args, 'research_export', None)
    config = {
        'paper_list': getattr(args, 'paper_list', None),
        'paper': getattr(args, 'paper', None),
        'openreview': getattr(args, 'openreview', None),
        'sample': getattr(args, 'sample', None),
        'sample_stratify_by': getattr(args, 'sample_stratify_by', None),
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
        'contact_email_set': bool(os.getenv('REFCHECKER_CONTACT_EMAIL')),
        'ncbi_api_key_set': bool(os.getenv('NCBI_API_KEY')),
        'llm': {key: value for key, value in (llm_config or {}).items()},
        'report_file': getattr(args, 'report_file', None),
        'report_format': getattr(args, 'report_format', None),
        'command_line': redact_command_line(sys.argv[1:]),
    }
    return ResearchRun(
        export_prefix=export_prefix,
        structured_sources=corpus.parse_structured_sources(getattr(args, 'structured_sources', None)),
        min_negative_sources=getattr(args, 'not_found_min_sources', 0) or 0,
        no_llm=bool(getattr(args, 'no_llm', False)),
        retry_failed=bool(getattr(args, 'retry_failed', False)),
        seed=getattr(args, 'seed', None),
        config=config,
        strata=strata or {},
        progress_stream=sys.stderr if export_prefix else None,
    )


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
            print(f'Error: {exc}')
            sample_code = EXIT_ERROR
        if sample_code != EXIT_OK and exit_code == EXIT_OK:
            exit_code = sample_code
    if exit_code in (EXIT_PARTIAL, EXIT_ALL_FAILED):
        scope = 'Some papers' if exit_code == EXIT_PARTIAL else 'All papers'
        print(f'{scope} failed or yielded no references; see '
              f'{research_run.export.papers_csv} (status, failure_reason). Exit code {exit_code}.')
    return exit_code
