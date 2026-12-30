"""``--check-retractions`` for single papers and bulk runs. Input, output and progress only."""

from __future__ import annotations

import argparse
import csv
import json
import logging
import os
import threading
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

from .check import Lookups, attach_notices, check_notices, summary_lines

logger = logging.getLogger(__name__)

CSV_COLUMNS = ('paper_id', 'paper_title', 'ref_index', 'ref_title', 'doi', 'arxiv_id', 'status', 'notice', 'notice_date', 'notice_doi',
               'notice_sources', 'already_said_in_reference', 'record_title', 'published_doi', 'published_venue', 'published_year',
               'published_status', 'lookup_failed')


def add_arguments(parser: argparse.ArgumentParser) -> None:
    """The option of ``academic-refchecker``."""
    parser.add_argument('--check-retractions', action='store_true',
                        help='After the check, look up retractions, withdrawals, expressions of concern, corrections and journal versions '
                             'of cited preprints (Crossref with Retraction Watch, OpenAlex, arXiv). Never changes a verification result')
    parser.add_argument('--retractions-output', metavar='PREFIX',
                        help='With --check-retractions: write PREFIX.notices.jsonl (one line per paper) and PREFIX.notices.csv')


def job_from_args(args: Any, printer: Callable[[str], None] = print) -> Optional['NoticeJob']:
    if not getattr(args, 'check_retractions', False):
        if getattr(args, 'retractions_output', None):
            raise ValueError('--retractions-output needs --check-retractions.')
        return None
    if getattr(args, 'benchmark', None):
        raise ValueError('--check-retractions cannot be used with --benchmark.')
    return NoticeJob(getattr(args, 'retractions_output', None), printer)


def _reference(ref: Dict[str, Any], outcome: Any, position: int) -> Dict[str, Any]:
    """A verified reference with the fields the web app stores for it."""
    data = outcome[2] if outcome and isinstance(outcome[2], dict) else {}
    external = data.get('externalIds') or {}
    return {**ref, 'index': position, 'original_reference': ref,
            'verified_doi': external.get('DOI') or data.get('doi') or '',
            'arxiv_id': ref.get('arxiv_id') or external.get('ArXiv') or data.get('arxiv_id') or ''}


def csv_rows(result: Dict[str, Any], paper: Dict[str, Any]) -> List[Dict[str, Any]]:
    """One row per notice, and one for each reference without any."""
    rows = []
    for item in result['results']:
        published = item['published'] or {}
        base = {
            'paper_id': paper.get('id'), 'paper_title': paper.get('title'), 'ref_index': item['index'], 'ref_title': item['title'],
            'doi': item['doi'], 'arxiv_id': item['arxiv_id'], 'status': item['status'],
            'already_said_in_reference': item['acknowledged'] if item['notices'] else '', 'record_title': item['record_title'],
            'published_doi': published.get('doi'), 'published_venue': published.get('venue') or published.get('journal_ref'),
            'published_year': published.get('year'), 'published_status': published.get('status'), 'lookup_failed': item.get('lookup_failed'),
        }
        for notice in item['notices'] or [{}]:
            rows.append({**base, 'notice': notice.get('label'), 'notice_date': notice.get('date'), 'notice_doi': notice.get('doi'),
                         'notice_sources': '; '.join(notice.get('sources') or [])})
    return rows


def _cell(value: Any) -> Any:
    """Text from a paper must not run as a spreadsheet formula."""
    if value is None:
        return ''
    return "'" + value if isinstance(value, str) and value[:1] in tuple('=+-@\t\r') else value


class NoticeJob:
    """Runs after the references of a paper are verified. Same hooks as the citation check."""

    def __init__(self, output: Optional[str] = None, printer: Callable[[str], None] = print, lookups: Optional[Lookups] = None):
        self.output, self.printer, self.lookups = output, printer, lookups
        self._staged: Dict[int, Tuple[List[Dict[str, Any]], Dict[str, Any]]] = {}
        self._lock = threading.Lock()

    def _run(self, references: List[Dict[str, Any]], paper: Dict[str, Any], several: bool) -> None:
        try:
            result = check_notices(references, self.lookups)
        except Exception as exc:  # noqa: BLE001 - the reference results must not be lost with it
            logger.error('notice check failed (%s)', type(exc).__name__, exc_info=True)
            self.printer(f'Notices: the lookup stopped because of an unexpected error ({type(exc).__name__}).')
            return
        attach_notices([ref['original_reference'] for ref in references], result)
        if self.output:
            os.makedirs(os.path.dirname(os.path.abspath(self.output)), exist_ok=True)
            with open(self._path('jsonl'), 'a' if several else 'w', encoding='utf-8') as handle:
                handle.write(json.dumps({'paper': paper, **result}, ensure_ascii=False) + '\n')
        self.printer(f"\n{paper.get('title') or paper.get('id')}" if several else '')
        for line in summary_lines(result):
            self.printer(line)

    def check_paper(self, checker: Any, paper: Any, results: Sequence[Tuple[Dict[str, Any], Any]], error_entries: Iterable[Dict[str, Any]],
                    info: Optional[Dict[str, Any]] = None) -> None:
        references = [_reference(ref, outcome, position) for position, (ref, outcome) in enumerate(results, 1)]
        self._run(references, info or {'id': paper.get_short_id(), 'title': getattr(paper, 'title', None)}, several=False)
        self.finish_files()

    def _path(self, suffix: str) -> str:
        return f'{self.output}.notices.{suffix}'

    def start_files(self, resume: bool) -> None:
        """A resumed run keeps the papers finished before."""
        if self.output and not resume and os.path.exists(self._path('jsonl')):
            os.remove(self._path('jsonl'))

    def stage(self, index: int, checker: Any, paper: Any, results: Sequence[Tuple[Dict[str, Any], Any]], info: Dict[str, Any]) -> None:
        with self._lock:
            self._staged[index] = ([_reference(ref, outcome, position) for position, (ref, outcome) in enumerate(results, 1)], info)

    def complete(self, index: int, error_entries: Iterable[Dict[str, Any]]) -> None:
        with self._lock:
            staged = self._staged.pop(index, None)
        if staged:
            self._run(*staged, several=True)

    def finish_files(self) -> None:
        """The table, from the last record of each paper."""
        if not self.output or not os.path.exists(self._path('jsonl')):
            return
        latest: Dict[str, Dict[str, Any]] = {}
        with open(self._path('jsonl'), 'r', encoding='utf-8') as handle:
            for number, line in enumerate(handle):
                if line.strip():
                    record = json.loads(line)
                    latest[str(record['paper'].get('input') or record['paper'].get('id') or number)] = record
        with open(self._path('csv'), 'w', encoding='utf-8-sig', newline='') as handle:
            writer = csv.DictWriter(handle, CSV_COLUMNS)
            writer.writeheader()
            for record in latest.values():
                writer.writerows({key: _cell(value) for key, value in row.items()} for row in csv_rows(record, record['paper']))
        self.printer(f"Notices written to {self._path('jsonl')} and {self._path('csv')}")

    def close(self) -> None:
        """Nothing stays open."""


class JobGroup:
    """Several follow-up checks behind the one hook the verifier has."""

    def __init__(self, jobs: Iterable[Any]):
        self.jobs = list(jobs)

    def __setattr__(self, name: str, value: Any) -> None:
        super().__setattr__(name, value)
        if name == 'should_stop':
            for job in self.jobs:
                job.should_stop = value

    @property
    def cut_short(self) -> bool:
        return any(getattr(job, 'cut_short', False) for job in self.jobs)

    def __getattr__(self, name: str) -> Callable[..., None]:
        if name not in ('check_paper', 'start_files', 'stage', 'complete', 'finish_files', 'close'):
            raise AttributeError(name)

        def call(*args: Any, **kwargs: Any) -> None:
            for job in self.jobs:
                getattr(job, name)(*args, **kwargs)
        return call


def group(*jobs: Any) -> Any:
    """The jobs that exist as one job, or None."""
    present = [job for job in jobs if job is not None]
    return JobGroup(present) if len(present) > 1 else next(iter(present), None)
