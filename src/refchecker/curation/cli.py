"""Command line for the full-text finder and the dataset curator.

``--paper`` runs one paper, ``--paper-list`` a batch; both use the same
engine as the web UI (:mod:`refchecker.retrieval.manifest` and
:mod:`refchecker.curation.run`).
"""

from __future__ import annotations

import argparse
import glob
import json
import os
import signal
import sys
import threading
from contextlib import contextmanager
from typing import Any, Callable, Dict, Iterator, List, Optional, Tuple

from refchecker.core import corpus
from refchecker.curation.schema import Schema, SchemaError, load_schema
from refchecker.retrieval import FinderOptions, UploadedFile
from refchecker.retrieval.documents import SUPPORTED_UPLOADS
from refchecker.utils.cli_support import output_path_error, print_error

EXIT_OK, EXIT_ERROR, EXIT_STOPPED = 0, 1, 130


def add_arguments(parser: argparse.ArgumentParser) -> None:
    finder = parser.add_argument_group(
        'full text', 'Find open-access full text for --paper or --paper-list. See docs/FULLTEXT_FINDER.md')
    finder.add_argument('--find-full-text', action='store_true',
                        help='Download open-access copies with a manifest of what was tried. Accepts a DOI, PMID, PMCID, '
                             'arXiv id, or a title as "title | first author | year"')
    finder.add_argument('--fulltext-output', type=str, default='fulltext', metavar='DIR',
                        help='Folder for the files and the manifest (default: ./fulltext)')
    finder.add_argument('--no-supplements', action='store_true',
                        help='Do not fetch supplementary files (full-text finder and dataset curator)')
    curator = parser.add_argument_group(
        'dataset curator', 'Extract a table from --paper or --paper-list, with a checked source for every cell. '
                           'Needs --llm-provider. See docs/DATASET_CURATOR.md')
    curator.add_argument('--curate', type=str, metavar='SCHEMA.json',
                         help='Extract the table defined in SCHEMA.json. Run the same command again to resume. In a .csv '
                              'paper list, a "files" column can name local files for a paper, separated by ;')
    curator.add_argument('--curate-output', type=str, default='dataset', metavar='DIR',
                         help='Run folder; exports are written to DIR/export (default: ./dataset)')
    curator.add_argument('--curate-include-unverified', action='store_true',
                         help='Also export values that were not found in the source, each with its status')
    curator.add_argument('--curate-retry-failed', action='store_true',
                         help='When resuming, also repeat papers that failed, had no text or were partly read')
    curator.add_argument('--curate-export-only', action='store_true',
                         help='Write the exports of the run in --curate-output again without calling a model')
    curator.add_argument('--curate-part-chars', type=int, default=120_000, metavar='N',
                         help='Characters of a paper sent to the model at once; longer papers are split (default: 120000)')
    curator.add_argument('--curate-max-calls', type=int, default=None, metavar='N',
                         help='Model calls per paper (default: 20)')
    curator.add_argument('--curate-max-tokens', type=int, default=None, metavar='N',
                         help='Stop the run when it has used N tokens. To resume, run the command again with a higher N, '
                              'or with 0 for no limit')
    curator.add_argument('--curate-max-usd', type=float, default=None, metavar='USD',
                         help='Stop the run at this cost. Only for models whose price is known. Resume it with a higher '
                              'amount, or with 0 for no limit')
    curator.add_argument('--propose-schema', type=str, metavar='TEXT',
                         help='Ask the model for a draft SCHEMA.json from a plain description, write it and stop')
    curator.add_argument('--schema-output', type=str, default='schema.json', metavar='FILE',
                         help='File for --propose-schema (default: ./schema.json)')


def _read_file(path: str) -> UploadedFile:
    with open(path, 'rb') as handle:
        return UploadedFile(os.path.basename(path), handle.read())


def _local_files(spec: str) -> Optional[List[str]]:
    """Paths when *spec* names a local file, folder or pattern; None for an identifier or title."""
    kind, value = corpus.detect_spec_type(spec)
    if kind == corpus.SPEC_FILE:
        return [value]
    if kind == corpus.SPEC_DIRECTORY:
        paths = [os.path.join(value, name) for name in sorted(os.listdir(value))]
    elif kind == corpus.SPEC_GLOB:
        paths = sorted(glob.glob(value, recursive=True))
    else:
        return None
    return [path for path in paths if path.lower().endswith(SUPPORTED_UPLOADS) and os.path.isfile(path)]


def load_inputs(args: Any) -> List[Tuple[str, List[UploadedFile]]]:
    """``(identifier or title, files)`` for each paper of --paper / --paper-list."""
    if bool(args.paper) == bool(args.paper_list):
        raise ValueError('use only one of --paper and --paper-list' if args.paper else 'give --paper or --paper-list')
    if args.paper == '-':
        raise ValueError('--paper - is only for checking references; save the document to a file first')
    if args.paper:
        entries = [corpus.CorpusEntry(spec=args.paper)]
        base = os.getcwd()
    else:
        entries = corpus.load_corpus_entries(args.paper_list)
        base = os.path.dirname(os.path.abspath(args.paper_list))
    inputs: List[Tuple[str, List[UploadedFile]]] = []
    for entry in entries:
        attached = [_read_file(os.path.join(base, os.path.expanduser(name.strip())))
                    for name in entry.metadata.get('files', '').split(';') if name.strip()]
        paths = _local_files(entry.spec)
        if paths is None:
            if entry.spec.lower().endswith(SUPPORTED_UPLOADS) and '://' not in entry.spec \
                    and not corpus.doi_from_url(entry.spec) and not entry.spec.startswith('10.'):
                raise ValueError(f'File not found: {entry.spec}')
            inputs.append((entry.spec, attached))
            continue
        if not paths:
            raise ValueError(f'no {", ".join(SUPPORTED_UPLOADS)} files in {entry.spec}')
        for path in paths:
            if not path.lower().endswith(SUPPORTED_UPLOADS):
                raise ValueError(f'{path} cannot be read here: use {", ".join(SUPPORTED_UPLOADS)}, or a DOI, PMID, PMCID, arXiv ID or title')
            inputs.append(('', [_read_file(path), *attached]))
    return inputs


@contextmanager
def _stop_on_interrupt() -> Iterator[Callable[[], bool]]:
    """Ctrl+C asks the run to stop cleanly; a second Ctrl+C ends it at once."""
    event = threading.Event()
    if threading.current_thread() is not threading.main_thread():
        yield event.is_set
        return
    previous = signal.getsignal(signal.SIGINT)

    def handler(_signal: int, _frame: Any) -> None:
        signal.signal(signal.SIGINT, previous)
        event.set()
        print('\nStopping after the current request. Press Ctrl+C again to end now.', file=sys.stderr)

    signal.signal(signal.SIGINT, handler)
    try:
        yield event.is_set
    finally:
        signal.signal(signal.SIGINT, previous)


def _finder_options(args: Any) -> FinderOptions:
    return FinderOptions(contact_email=os.getenv('REFCHECKER_CONTACT_EMAIL') or None,
                         ncbi_api_key=os.getenv('NCBI_API_KEY') or None, supplements=not args.no_supplements,
                         cache_dir=os.path.join(args.cache, 'fulltext') if args.cache else None)


def run_finder(args: Any) -> int:
    from refchecker.retrieval import models as m
    from refchecker.retrieval.manifest import find_many

    inputs = load_inputs(args)

    def progress(event: Dict[str, Any]) -> None:
        paper = event.get('paper')
        if paper:
            print(f"[{event['completed']}/{event['total']}] {paper['requested']}: {paper['message']}")
            for step in paper['trace']:
                if step['status'] != m.SKIPPED or step['reason'] != 'found in an earlier step':
                    print(f"    {step['source']}: {step['message']}")
            for item in paper['supplements']:
                print(f"    Supplement {item['name']}: {item['status'].replace('_', ' ')}"
                      + (f" ({item['reason']})" if item['reason'] else ''))
            for warning in paper['warnings']:
                print(f'    Note: {warning}')

    with _stop_on_interrupt() as stopped:
        manifest = find_many(inputs, args.fulltext_output, options=_finder_options(args), progress=progress, should_stop=stopped)
        interrupted = stopped()
    counts = ', '.join(f"{number} {name.replace('_', ' ')}" for name, number in sorted(manifest['counts'].items()))
    print(f"{_count(manifest['requested'], 'paper')}: {counts}")
    print(f"Files and manifest: {args.fulltext_output}")
    if interrupted:
        return EXIT_STOPPED
    return EXIT_OK if manifest['counts'].get(m.RESULT_FOUND) else EXIT_ERROR


def _provider(args: Any, ask_key: Callable[[str], Optional[str]]) -> Any:
    from refchecker.llm.base import create_llm_provider

    if not args.llm_provider:
        raise ValueError('this needs a language model: add --llm-provider and, if you like, --llm-model')
    key = ask_key(args.llm_provider)
    if key is None and args.llm_provider not in ('vllm', 'litellm', 'chatgpt'):
        raise ValueError(f'an API key is required for {args.llm_provider}')
    provider = create_llm_provider(args.llm_provider, {
        'model': args.llm_model, 'api_key': key, 'endpoint': args.llm_endpoint})
    if provider is None or not provider.is_available():
        raise ValueError(f'{args.llm_provider} is not available: check the API key and that its package is installed')
    return provider


def load_schema_file(path: str) -> Schema:
    """A schema file. A draft written by --propose-schema must be confirmed in the file first."""
    with open(path, 'r', encoding='utf-8') as handle:
        try:
            data = json.load(handle)
        except ValueError as exc:
            raise ValueError(f'{path} is not valid JSON ({exc})') from exc
    schema = load_schema(data)
    if isinstance(data, dict) and 'confirmed' not in data:
        schema.confirmed = True
    if not schema.confirmed:
        raise ValueError(f'{path} is a draft proposed by a model. Check the fields, then set "confirmed" to true in the file.')
    return schema


def run_proposal(args: Any, ask_key: Callable[[str], Optional[str]]) -> int:
    from refchecker.curation.run import propose_schema

    if os.path.exists(args.schema_output):
        raise ValueError(f'{args.schema_output} already exists; choose another file with --schema-output')
    problem = output_path_error(args.schema_output)
    if problem:
        raise ValueError(problem)
    if not args.propose_schema.strip():
        raise ValueError('--propose-schema needs a description of the table, for example "sample size and dose per study arm"')
    schema, _usage = propose_schema(_provider(args, ask_key), args.propose_schema)
    with open(args.schema_output, 'w', encoding='utf-8') as handle:
        json.dump(schema.to_dict(), handle, indent=2, ensure_ascii=False)
        handle.write('\n')
    print(f'Draft with {len(schema.fields)} fields: {args.schema_output}')
    print('Check and edit it, set "confirmed" to true, then run --curate with it.')
    return EXIT_OK


def write_exports(folder: Any, include_unverified: bool) -> List[str]:
    from refchecker.curation import export

    directory = os.path.join(folder.path, 'export')
    os.makedirs(directory, exist_ok=True)
    built = export.build(folder, include_unverified=include_unverified)
    files = {'dataset.xlsx': export.xlsx(built), **export.csv_files(built)}
    for name, data in files.items():
        with open(os.path.join(directory, name), 'wb') as handle:
            handle.write(data)
    return [os.path.join(directory, name) for name in files]


def _count(number: int, noun: str) -> str:
    return f"{number:,} {noun}{'' if number == 1 else 's'}"


def usage_text(usage: Dict[str, Any]) -> str:
    text = f"{usage['input_tokens']:,} tokens in, {usage['output_tokens']:,} out in {_count(usage['calls'], 'model call')}"
    if usage['calls_without_tokens']:
        text += f" ({_count(usage['calls_without_tokens'], 'call')} without token counts)"
    return text + ('. Cost not known for this model.' if usage['cost_usd'] is None else f". About ${usage['cost_usd']:.4f}, from listed prices.")


def run_curation(args: Any, ask_key: Callable[[str], Optional[str]]) -> int:
    from refchecker.curation import export, run as runner
    from refchecker.llm import completion

    folder = runner.RunFolder(args.curate_output)
    if args.curate_export_only:
        paths = write_exports(folder, args.curate_include_unverified)
        print('Exports: ' + ', '.join(paths))
        return EXIT_OK
    schema = load_schema_file(args.curate)
    provider = _provider(args, ask_key)
    calls = args.curate_max_calls if args.curate_max_calls is not None else runner.RunOptions.max_calls_per_paper
    options = runner.RunOptions(
        supplements=not args.no_supplements, max_input_chars=args.curate_part_chars, max_calls_per_paper=calls,
        max_tokens_per_run=args.curate_max_tokens, max_usd_per_run=args.curate_max_usd)
    papers = [runner.PaperInput(spec, files) for spec, files in load_inputs(args)]
    if folder.exists():
        config = folder.config
        if config['schema_version'] != schema.digest():
            raise ValueError(f'{args.curate_output} holds a run with other fields. Choose another --curate-output.')
        if not runner.same_papers(config, papers):
            raise ValueError(f'{args.curate_output} holds a run with other papers or files. Choose another --curate-output.')
        print(f'Resuming the run in {args.curate_output}')
        limits = {'max_tokens_per_run': args.curate_max_tokens, 'max_usd_per_run': args.curate_max_usd,
                  'max_calls_per_paper': args.curate_max_calls}
        for change in runner.prepare_resume(folder, provider, limits=limits, retry_failed=args.curate_retry_failed):
            print(f"New limit, {change['limit'].replace('_', ' ')}: {change['to'] if change['to'] is not None else 'none'}")
        kept = config['options']
        if (kept['max_input_chars'], kept['supplements']) != (args.curate_part_chars, not args.no_supplements):
            print(f"Note: the run keeps its first settings: {kept['max_input_chars']} characters at once, supplementary files "
                  f"{'included' if kept['supplements'] else 'left out'}. Use another --curate-output to change them.")
    else:
        runner.create_run(args.curate_output, schema, papers, provider=completion.provider_id(provider),
                          model=completion.model_id(provider), options=options, custom_endpoint=bool(args.llm_endpoint))
        print(f'Text of {_count(len(folder.config["papers"]), "paper")} is sent to {completion.provider_id(provider)}, '
              f'{completion.model_id(provider)}.')
    for unit in schema.unknown_units():
        print(f'Note: "{unit}" is not a unit this tool can convert. Values are kept only when the paper uses the same unit.')

    def on_event(event: Dict[str, Any]) -> None:
        if event['finished_paper']:
            record = folder.paper(event['finished_paper'])
            detail = f": {record['reason']}" if record['reason'] else ''
            print(f"[{event['completed']}/{event['total']}] {record['label']}: {record['status'].replace('_', ' ')}, "
                  f"{_count(len(record['rows']), 'row')}{detail}")
            for part in record['parts']:
                if part['status'] == 'not_used' and part['reason'] not in detail:
                    print(f"    Note: {part['reason']}")
            for item in record['candidates']:
                print(f"    Candidate: {item['spec']}  {item['title']}")

    with _stop_on_interrupt() as stopped:
        state = runner.CurationRun(folder, provider, finder_options=_finder_options(args), on_event=on_event,
                                   should_stop=stopped).run(retry_failed=args.curate_retry_failed)
    paths = write_exports(folder, args.curate_include_unverified)
    result = export.summary(folder)
    cells = result['cells']
    if result['outcome'] in ('finished_with_gaps', 'no_rows'):
        print('Finished with gaps: some papers were not read in full.' if result['rows'] else 'Finished without rows.')
    print(f"{_count(result['rows'], 'row')} from {result['papers_with_rows']} of {_count(result['papers'], 'paper')}. {_count(cells['verified'], 'value')} found in source, "
          f"{cells['unverified'] + cells['conflict']} not verified, {cells['not_found']} not reported by the model.")
    print(export.MEANING)
    print(usage_text(result['usage']))
    if state['reason']:
        again = ('Run it again with a higher --curate-max-tokens or --curate-max-usd to resume.' if state['status'] == runner.RUN_BUDGET
                 else 'Run the same command again to resume.')
        print(f"Stopped: {state['reason']} {again}")
    print('Exports: ' + ', '.join(paths))
    if state['status'] == runner.RUN_CANCELLED:
        return EXIT_STOPPED
    read = result['paper_states'][runner.DONE] + result['paper_states'][runner.PARTLY_READ]
    return EXIT_OK if state['status'] == runner.RUN_COMPLETED and read else EXIT_ERROR


def run_command(args: Any, ask_key: Callable[[str], Optional[str]]) -> Optional[int]:
    """Run the command the arguments ask for, or return None when they ask for none."""
    chosen = [name for name, value in (
        ('--find-full-text', args.find_full_text), ('--curate', args.curate), ('--propose-schema', args.propose_schema is not None),
        ('--curate-export-only', args.curate_export_only)) if value]
    if not chosen:
        return None
    try:
        if len(chosen) > 1:
            raise ValueError(f"use only one of {' and '.join(chosen)}")
        if args.find_full_text:
            return run_finder(args)
        if args.propose_schema is not None:
            return run_proposal(args, ask_key)
        return run_curation(args, ask_key)
    except SchemaError as exc:
        for item in exc.errors:
            place = f"Field {item['field'] + 1}: " if item['field'] is not None else ''
            print_error(f"{place}{item['message']}")
    except (ValueError, OSError) as exc:
        print_error(exc)
    return EXIT_ERROR
