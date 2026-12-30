"""Citation check for the command line and bulk runs.

Turns verifier results into the reference rows the web app uses, reads the
manuscript, and calls :func:`refchecker.claims.pipeline.run_citation_check`.
Only input, output and progress live here.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

from . import export
from .document import Document, PdfReaderMissing, document_from_file, document_from_pdf, document_from_text, pdf_reader_available
from .model import ClaimModel
from .pipeline import DEFAULT_MAX_CLAIMS, MAX_CLAIMS_LIMIT, Options, run_citation_check, scan, scan_summary
from .sources import Source, UploadError, source_from_upload
from .budget import price_basis

logger = logging.getLogger(__name__)


class ClaimCheckError(ValueError):
    """The citation check cannot run as asked; the message is for the user."""


# ---------------------------------------------------------------------------
# Command-line options (shared by both CLIs)
# ---------------------------------------------------------------------------

def add_arguments(parser: argparse.ArgumentParser, *, evaluation: bool = False) -> None:
    group = parser.add_argument_group(
        'citation check',
        'Compare the sentences that cite a reference with the text of the cited work. Needs --llm-provider. Sentences from '
        'the paper and passages from the sources are sent to that provider. See docs/CITATION_CHECK.md.')
    group.add_argument('--check-claims', action='store_true', help='Check whether each cited work supports the sentence that cites it')
    group.add_argument('--claims-max', type=int, default=DEFAULT_MAX_CLAIMS, metavar='N',
                       help=f'Check at most N claims per paper, in document order (default: {DEFAULT_MAX_CLAIMS}, at most {MAX_CLAIMS_LIMIT})')
    group.add_argument('--claims-max-calls', type=int, metavar='N', help='Stop after N model calls per paper (default: 4 per claim)')
    group.add_argument('--claims-max-tokens', type=int, metavar='N', help='Stop before N tokens per paper are used')
    group.add_argument('--claims-max-usd', type=float, metavar='USD',
                       help='Stop before this estimated cost per paper. Refused when the price of the model is not known')
    group.add_argument('--claims-output', metavar='PREFIX',
                       help='Write the audit to PREFIX.claims.json and PREFIX.claims.csv (several papers: PREFIX.claims.jsonl and .csv)')
    group.add_argument('--claims-fulltext', action='append', metavar='REF=FILE',
                       help='Use a PDF you have as the full text of reference number REF (repeatable; one paper only)')
    group.add_argument('--claims-fulltext-confirmed', action='store_true',
                       help='Accept --claims-fulltext files even when the title of the reference is not found in them')
    group.add_argument('--claims-no-cache', action='store_true', help='Ask the model again instead of using cached answers')
    if evaluation:
        group.add_argument('--evaluate-claims', metavar='LABELS',
                           help='Score verdicts against claims you labelled (CSV, JSON or JSONL) and exit')
        group.add_argument('--claims-predictions', metavar='FILE', help='With --evaluate-claims: the audit export to score')
        group.add_argument('--claims-eval-output', metavar='FILE', help='With --evaluate-claims: also write the scores as JSON')
        group.add_argument('--claims-eval-repeat', type=int, default=1, metavar='K',
                           help='With --evaluate-claims and a model: judge every claim K times without the cache and report agreement')


def options_from_args(args: Any, cache_dir: Optional[str] = None) -> Options:
    return Options(
        max_claims=DEFAULT_MAX_CLAIMS if getattr(args, 'claims_max', None) is None else args.claims_max, max_calls=getattr(args, 'claims_max_calls', None),
        max_tokens=getattr(args, 'claims_max_tokens', None), max_usd=getattr(args, 'claims_max_usd', None),
        use_cache=not getattr(args, 'claims_no_cache', False), cache_dir=cache_dir)


def parse_fulltext(values: Optional[Iterable[str]]) -> Dict[int, str]:
    out: Dict[int, str] = {}
    for value in values or []:
        number, separator, path = value.partition('=')
        if not separator or not number.strip().isdigit() or not path.strip():
            raise ClaimCheckError(f'--claims-fulltext takes REF=FILE, for example 12=paper.pdf (got "{value}").')
        if not os.path.isfile(path.strip()):
            raise ClaimCheckError(f'--claims-fulltext: the file {path.strip()} was not found.')
        out[int(number)] = path.strip()
    return out


# ---------------------------------------------------------------------------
# Reference rows
# ---------------------------------------------------------------------------

def reference_row(reference: Dict[str, Any], position: int, errors: Optional[List[Dict[str, Any]]], url: Optional[str],
                  verified_data: Optional[Dict[str, Any]], assessment: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """One verifier result in the shape the web app stores."""
    from refchecker.core.reference_status import classify_verification_result, split_errors_and_warnings
    from refchecker.utils.enrichment import build_enrichment

    status, sanitized = classify_verification_result(reference, verified_data, errors, url)
    problems, warnings = split_errors_and_warnings(sanitized)
    problems += [item for item in sanitized if item.get('error_type') == 'unverified'
                 and not item.get('is_warning') and not item.get('is_suggestion')]
    suggestions = [{'suggestion_type': item.get('error_type') or 'info', 'suggestion_details': item.get('error_details', '')}
                   for item in sanitized if item.get('is_suggestion')]
    verdict = (assessment or {}).get('verdict')
    if verdict == 'LIKELY':
        status = 'hallucination'
    elif verdict == 'UNLIKELY' and status == 'unverified' and str((assessment or {}).get('link') or '').startswith('http'):
        status, problems = 'verified', []
    data = verified_data if isinstance(verified_data, dict) else {}
    external = data.get('externalIds') or {}
    return {
        'index': position + 1, 'original_reference': reference,
        'title': reference.get('title') or reference.get('cited_url') or reference.get('url') or '',
        'authors': reference.get('authors') or [], 'year': reference.get('year') or None,
        'venue': reference.get('venue') or reference.get('journal'), 'cited_url': reference.get('cited_url') or reference.get('url'),
        'doi': str(reference.get('doi') or external.get('DOI') or data.get('doi') or '').strip().lower() or None,
        'arxiv_id': str(reference.get('arxiv_id') or external.get('ArXiv') or data.get('arxiv_id') or '').strip().lower() or None,
        'status': status, 'errors': problems, 'warnings': warnings, 'suggestions': suggestions,
        'matched_database': data.get('_matched_database'), 'hallucination_assessment': assessment,
        'enrichment': build_enrichment(data) if data else {}, 'retraction': reference.get('retraction'),
    }


def rows_from_results(results: Sequence[Tuple[Dict[str, Any], Any]], error_entries: Iterable[Dict[str, Any]],
                      backfill: bool = True) -> List[Dict[str, Any]]:
    """Rows for ``(reference, (errors, url, verified_data))`` pairs in list order."""
    assessments = {id(entry.get('original_reference')): entry.get('hallucination_assessment') for entry in error_entries}
    if backfill:
        # The web app fills in missing abstracts the same way before it stores a row.
        from refchecker.utils.enrichment import backfill_enrichment

        def fill(item: Tuple[Dict[str, Any], Any]) -> None:
            reference, outcome = item
            if isinstance(outcome[2], dict) and outcome[2] and not outcome[2].get('abstract'):
                try:
                    backfill_enrichment(outcome[2], reference)
                except Exception as exc:  # noqa: BLE001 - an abstract is optional
                    logger.debug('abstract lookup failed: %s', type(exc).__name__)

        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(fill, results))
    return [reference_row(reference, position, errors, url, data, assessments.get(id(reference)))
            for position, (reference, (errors, url, data)) in enumerate(results)]


# ---------------------------------------------------------------------------
# The manuscript
# ---------------------------------------------------------------------------

def paper_document(checker: Any, paper: Any) -> Document:
    """The citing paper as the verifier saw it. Raises ``ValueError`` without readable text."""
    path = getattr(paper, 'file_path', None)
    if getattr(paper, 'is_bibtex', False):
        return document_from_text('')
    if path and not getattr(paper, 'is_url', False) and not str(path).lower().endswith('.pdf'):
        return document_from_file(path)
    data = getattr(paper, '_claims_pdf', None)
    if data is None and hasattr(checker, 'download_pdf') and (path or getattr(paper, 'pdf_url', None) or
                                                              re.match(r'^\d{4}\.\d{4,5}', str(paper.get_short_id()))):
        content = checker.download_pdf(paper)
        data = content.getvalue() if content else None
    if not data:
        return document_from_text('')
    return document_from_pdf(data)


def document_for_source(source: str, source_type: str, cache_dir: Optional[str] = None) -> Document:
    """The citing paper from a local file, an arXiv id or a URL. Raises ``ValueError`` when it cannot be read."""
    if source_type == 'file' or os.path.isfile(source):
        if source.lower().endswith(('.bib', '.bbl')):
            return document_from_text('')
        return document_from_file(source)
    from refchecker.utils.cache_utils import cached_pdf
    from refchecker.utils.url_utils import construct_arxiv_url, download_pdf_bytes, extract_arxiv_id_from_url, validate_remote_fetch_url

    held = cached_pdf(cache_dir, source)
    if held is not None:
        return document_from_pdf(held.getvalue())
    arxiv_id = extract_arxiv_id_from_url(source) or (source.strip() if re.match(r'^\d{4}\.\d{4,5}(v\d+)?$', source.strip()) else None)
    url = construct_arxiv_url(arxiv_id, url_type='pdf') if arxiv_id else source
    try:
        data = download_pdf_bytes(validate_remote_fetch_url(url), timeout=30, max_retry_seconds=45.0)
    except Exception as exc:
        raise ClaimCheckError(f'The paper could not be downloaded ({type(exc).__name__}).') from exc
    return document_from_pdf(data)


# ---------------------------------------------------------------------------
# Runs
# ---------------------------------------------------------------------------


class ClaimCheckJob:
    """The citation check of a CLI or bulk run."""

    def __init__(self, options: Options, model_factory: Callable[[], ClaimModel], *, output: Optional[str] = None,
                 fulltext: Optional[Dict[int, str]] = None, fulltext_confirmed: bool = False,
                 printer: Callable[[str], None] = print, several: bool = False, fetch: Optional[Callable] = None,
                 backfill: bool = True):
        self.options = options
        self.output = output
        self.printer = printer
        self.several = several
        self.fetch = fetch
        self.backfill = backfill
        self._fulltext = fulltext or {}
        self._confirmed = fulltext_confirmed
        self._factory = model_factory
        self._model: Optional[ClaimModel] = None
        self._staged: Dict[int, Tuple[Any, List[Tuple[Dict[str, Any], Any]], Dict[str, Any]]] = {}
        #: Asked while a check is going; a check ended by it is not complete (``cut_short``).
        self.should_stop: Callable[[], bool] = lambda: False
        self.cut_short = False
        self._lock = threading.Lock()
        self.runs = 0

    @property
    def model(self) -> ClaimModel:
        if self._model is None:
            self._model = self._factory()
            if not self._model.available:
                raise ClaimCheckError('The language model is not available. Check the provider, model and API key.')
        return self._model

    def _uploads(self, rows: Sequence[Dict[str, Any]], references: Sequence[Dict[str, Any]]) -> Dict[str, Source]:
        uploads = {}
        for number, path in self._fulltext.items():
            row = next((item for item in rows if item['number'] == number), None)
            if row is None:
                raise ClaimCheckError(f'--claims-fulltext: there is no reference number {number}.')
            with open(path, 'rb') as handle:
                data = handle.read()
            try:
                source = source_from_upload(references[row['position']], data, confirmed=self._confirmed)
            except UploadError as exc:
                raise ClaimCheckError(f'{path}: {exc}') from exc
            if source.identity == 'mismatch':
                self.printer(f'  The title of reference {number} was not found in {os.path.basename(path)}. '
                             'Check the file, then add --claims-fulltext-confirmed to use it.')
            uploads[row['ref_id']] = source
        return uploads

    def check(self, document: Document, references: Sequence[Dict[str, Any]], paper: Optional[Dict[str, Any]] = None
              ) -> Dict[str, Any]:
        """Run one paper, print the report and write the audit."""
        planned = scan(document, references)
        uploads = self._uploads(planned.references, planned.raw_references)
        summary = scan_summary(planned, self.options, uploads)
        if not summary['abstained']:
            self.printer(f"Citation check: {summary['sentences']} sentences cite {summary['references_cited']} references. "
                         f"At most {self.options.max_claims} claims and {summary['calls_at_most']} model calls.")
            if summary['references_need_file']:
                self.printer(f"  {summary['references_need_file']} of the cited references were not matched to a record, so no text is fetched "
                             'for them. Use --claims-fulltext REF=FILE to supply it.')
        stop = threading.Event()
        box: Dict[str, Any] = {}

        def work() -> None:
            try:
                model = None if summary['abstained'] else self.model
                box['run'] = run_citation_check(document, references, model, self.options, uploads=uploads,
                                                should_stop=stop.is_set, fetch=self.fetch, cache_scope='local')
            except BaseException as exc:  # noqa: BLE001 - re-raised on the calling thread
                box['error'] = exc

        thread = threading.Thread(target=work, name='citation-check', daemon=True)
        thread.start()
        interrupted = False
        while thread.is_alive():
            try:
                thread.join(timeout=0.5)
                if self.should_stop() and not stop.is_set():
                    self.cut_short = True
                    stop.set()
            except KeyboardInterrupt:
                interrupted = True
                self.printer('Stopping after the calls in progress.')
                stop.set()
        if 'error' in box:
            raise box['error']
        run = box['run']
        self._report(run, paper)
        if interrupted:
            raise KeyboardInterrupt
        return run

    def check_paper(self, checker: Any, paper: Any, results: Sequence[Tuple[Dict[str, Any], Any]],
                    error_entries: Iterable[Dict[str, Any]], info: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
        """As :meth:`check`, for a paper the verifier just finished. Problems are printed, not raised."""
        info = info or {'title': getattr(paper, 'title', None), 'id': paper.get_short_id()}
        try:
            document = paper_document(checker, paper)
            return self.check(document, rows_from_results(results, error_entries, self.backfill), info)
        except (ValueError, OSError) as exc:
            self.printer(f'Citation check: {exc}')
            return None
        except Exception as exc:  # noqa: BLE001 - the reference results must not be lost with it
            logger.error('citation check failed (%s)', type(exc).__name__, exc_info=True)
            self.printer(f'Citation check: it stopped because of an unexpected error ({type(exc).__name__}).')
            return None

    # -- bulk ----------------------------------------------------------------

    def stage(self, index: int, checker: Any, paper: Any, results: Sequence[Tuple[Dict[str, Any], Any]], info: Dict[str, Any]) -> None:
        """Keep what a finished bulk paper needs; the reference review may still be running."""
        try:
            document = paper_document(checker, paper)
        except (ValueError, OSError) as exc:
            logger.info('citation check: the paper could not be read (%s)', type(exc).__name__)
            document = document_from_text('')
            document.warnings.append(f'unreadable: {exc}')
            self.printer(f"Citation check for {info.get('id')}: {exc}")
        with self._lock:
            self._staged[index] = (document, list(results), info)

    def complete(self, index: int, error_entries: Iterable[Dict[str, Any]]) -> None:
        """Check a staged paper once its references are final."""
        with self._lock:
            staged = self._staged.pop(index, None)
        if staged is None:
            return
        document, results, info = staged
        try:
            self.check(document, rows_from_results(results, error_entries, self.backfill), info)
        except KeyboardInterrupt:
            self.finish_files()     # the table holds what was finished before Ctrl+C
            raise
        except (ValueError, OSError) as exc:
            self.printer(f"Citation check for {info.get('id')}: {exc}")
        except Exception as exc:  # noqa: BLE001 - the other papers go on
            logger.error('citation check failed (%s)', type(exc).__name__, exc_info=True)
            self.printer(f"Citation check for {info.get('id')}: it stopped because of an unexpected error ({type(exc).__name__}).")

    # -- output --------------------------------------------------------------

    def _path(self, suffix: str) -> str:
        return f'{self.output}.claims.{suffix}'

    def start_files(self, resume: bool) -> None:
        """Begin the files of a run over several papers."""
        if self.output and self.several and not resume and os.path.exists(self._path('jsonl')):
            os.remove(self._path('jsonl'))

    def _report(self, run: Dict[str, Any], paper: Optional[Dict[str, Any]]) -> None:
        self.runs += 1
        if self.several:
            self.printer(f"Citation check for {(paper or {}).get('id')}: {export.headline(run)}")
        else:
            self.printer('')
            for line in export.text_report(run):
                self.printer(line)
        if not self.output:
            return
        folder = os.path.dirname(os.path.abspath(self.output))
        os.makedirs(folder, exist_ok=True)
        if self.several:
            line = (json.dumps(export.audit(run, paper=paper), ensure_ascii=False) + '\n').encode('utf-8', 'replace')
            with open(self._path('jsonl'), 'ab') as handle:
                handle.write(line)
            return
        export.write_file(self._path('json'), export.to_json(run, paper=paper))
        export.write_file(self._path('csv'), export.to_csv(run))
        self.printer(f"Citation check written to {self._path('json')} and {self._path('csv')}")

    def finish_files(self) -> None:
        """Write the table for several papers from the per-paper records (the last record of a paper counts)."""
        if not (self.output and self.several and os.path.exists(self._path('jsonl'))):
            return
        latest: Dict[str, Dict[str, Any]] = {}
        with open(self._path('jsonl'), 'r', encoding='utf-8') as handle:
            for line in handle:
                if line.strip():
                    record = json.loads(line)
                    latest[str((record.get('paper') or {}).get('input') or record['run_id'])] = record
        rows = []
        for record in latest.values():
            paper = record.get('paper') or {}
            # An audit has the sentence on every claim; rebuild the lookup the table needs.
            sentences = {claim['sentence_id']: {'id': claim['sentence_id'], 'text': claim['sentence'], 'start': claim['sentence_start'],
                                                'end': claim['sentence_end'], 'page': claim['page']} for claim in record['claims']}
            for row in export.csv_rows({**record, 'sentences': list(sentences.values())}):
                rows.append({'paper_id': paper.get('id'), 'paper_title': paper.get('title'), 'paper_input': paper.get('input'), **row})
        export.write_file(self._path('csv'), export.rows_to_csv(rows, ('paper_id', 'paper_title', 'paper_input', *export.CSV_COLUMNS)))
        self.printer(f"Citation check written to {self._path('jsonl')} and {self._path('csv')}")

    def close(self) -> None:
        model, self._model = self._model, None
        if model is not None:
            model.close()


def job_from_args(args: Any, *, provider: Optional[str], model: Optional[str], api_key: Optional[str], endpoint: Optional[str],
                  cache_dir: Optional[str] = None, several: bool = False, printer: Callable[[str], None] = print
                  ) -> Optional[ClaimCheckJob]:
    """The job for parsed arguments, or None without ``--check-claims``. Raises ``ValueError``."""
    if not getattr(args, 'check_claims', False):
        given = [name for name in ('claims_output', 'claims_fulltext', 'claims_fulltext_confirmed', 'claims_no_cache',
                                   'claims_max_calls', 'claims_max_tokens', 'claims_max_usd') if getattr(args, name, None)]
        if getattr(args, 'claims_max', DEFAULT_MAX_CLAIMS) != DEFAULT_MAX_CLAIMS:
            given.append('claims_max')
        if given:
            raise ClaimCheckError(f"--{given[0].replace('_', '-')} needs --check-claims.")
        return None
    if getattr(args, 'no_llm', False) or not provider:
        raise ClaimCheckError('--check-claims needs a language model. Add --llm-provider.')
    if not pdf_reader_available():
        raise ClaimCheckError(str(PdfReaderMissing()))
    options = options_from_args(args, cache_dir)
    factory = lambda: ClaimModel(provider, model, api_key=api_key, endpoint=endpoint)  # noqa: E731
    from refchecker.config.settings import DEFAULT_EXTRACTION_MODELS
    try:
        options.validate(price_basis(provider, model or DEFAULT_EXTRACTION_MODELS.get(provider)))
    except ValueError as exc:
        raise ClaimCheckError(str(exc)) from exc
    fulltext = parse_fulltext(getattr(args, 'claims_fulltext', None))
    if fulltext and several:
        raise ClaimCheckError('--claims-fulltext works with one paper only.')
    return ClaimCheckJob(options, factory, output=getattr(args, 'claims_output', None), fulltext=fulltext,
                         fulltext_confirmed=bool(getattr(args, 'claims_fulltext_confirmed', False)), several=several, printer=printer)


def run_evaluation(args: Any, *, provider: Optional[str], model: Optional[str], api_key: Optional[str], endpoint: Optional[str],
                   cache_dir: Optional[str] = None, printer: Callable[[str], None] = print) -> int:
    """``--evaluate-claims``: print the scores and return an exit code."""
    from refchecker.utils.cli_support import output_path_error, print_error
    from .evaluate import EvaluationError, evaluate, format_result

    problem = output_path_error(getattr(args, 'claims_eval_output', None))
    if problem:
        print_error(problem)
        return 1

    claim_model = None
    try:
        if provider and not getattr(args, 'claims_predictions', None):
            claim_model = ClaimModel(provider, model, api_key=api_key, endpoint=endpoint)
        options = options_from_args(args, cache_dir)
        options.max_claims = MAX_CLAIMS_LIMIT
        result = evaluate(args.evaluate_claims, getattr(args, 'claims_predictions', None), model=claim_model, options=options,
                          repeat=max(1, getattr(args, 'claims_eval_repeat', 1) or 1), seed=getattr(args, 'seed', 0) or 0)
    except (EvaluationError, OSError, ValueError) as exc:
        print_error(exc)
        return 1
    finally:
        if claim_model is not None:
            claim_model.close()
    for line in format_result(result):
        printer(line)
    if getattr(args, 'claims_eval_output', None):
        with open(args.claims_eval_output, 'w', encoding='utf-8') as handle:
            json.dump(result, handle, ensure_ascii=False, indent=2)
        printer(f'Scores written to {args.claims_eval_output}')
    return 0
