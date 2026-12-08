"""Mocked sources for the Semantic Scholar pause-scope tests (no network).

Shared by ``test_s2_pause_scope.py`` and by the before/after timing
simulation. It only uses interfaces that predate the pause-scope change, so
the same fixed reference set can be run against an older checkout to record
the "before" research-export rows the tests compare against.
"""

from __future__ import annotations

import json
import threading
from typing import Any, Dict, List, Optional
from unittest.mock import patch

import requests

from refchecker.checkers.enhanced_hybrid_checker import EnhancedHybridReferenceChecker
from refchecker.checkers.semantic_scholar import NonArxivReferenceChecker
from refchecker.core import research_export as rx
from refchecker.utils import semantic_scholar_http as s2http
from refchecker.utils.http_throttle import HostThrottle

CONTEXT = {'paper_id': 'doi:10.1000/citing', 'input_spec': 'doi:10.1000/citing', 'extraction_method': 'crossref_deposited'}


class FakeClock:
    """Virtual time for one thread at a time: sleeping advances it."""

    def __init__(self, start: float = 1000.0):
        self.now = start
        self.sleeps: List[tuple] = []
        self._lock = threading.Lock()

    def time(self) -> float:
        with self._lock:
            return self.now

    def sleep(self, seconds: float) -> None:
        with self._lock:
            self.sleeps.append((threading.current_thread().name, seconds))
            self.now += seconds


def response(status: int, payload: Any = None, headers: Optional[Dict[str, str]] = None) -> requests.Response:
    resp = requests.Response()
    resp.status_code = status
    resp._content = json.dumps(payload if payload is not None else {}).encode()
    resp.headers['Content-Type'] = 'application/json'
    for key, value in (headers or {}).items():
        resp.headers[key] = value
    return resp


def paper(token: str, title: str, authors: List[str], year: int, venue: str, doi: str) -> Dict[str, Any]:
    """A complete Semantic Scholar record (rich keys present: no top-up call)."""
    return {
        'paperId': f's2-{token}', 'title': title, 'authors': [{'name': name} for name in authors],
        'year': year, 'venue': venue, 'externalIds': {'DOI': doi},
        'url': f'https://www.semanticscholar.org/paper/s2-{token}',
        'abstract': 'An abstract.', 'tldr': {'model': 'x', 'text': 'A summary.'},
        'citationCount': 3, 'referenceCount': 7,
    }


class FakeS2Session:
    """Semantic Scholar over a script per reference token.

    A token (a word of the title, or an arXiv id) selects the script of the
    request whose URL or ``query`` contains it. Script entries: ``'ok'``
    (the record), ``'none'`` (no match), or an HTTP status such as 429.
    The last entry repeats.
    """

    def __init__(self, records: Dict[str, Dict[str, Any]], scripts: Dict[str, List[Any]],
                 retry_after: str = '20', latency: float = 0.0, clock: Any = None):
        self.headers: Dict[str, str] = {}
        self.records = records
        self.scripts = {token: list(script) for token, script in scripts.items()}
        self.retry_after = retry_after
        self.latency = latency
        self.clock = clock
        self.calls: List[tuple] = []
        self._lock = threading.Lock()

    def _token(self, url: str, params: Dict[str, Any]) -> Optional[str]:
        haystack = f"{url} {(params or {}).get('query', '')}".lower()
        for token in self.scripts:
            if token.lower() in haystack:
                return token
        return None

    def next_answer(self, token: Optional[str]) -> Any:
        with self._lock:
            script = self.scripts.get(token) if token else None
            if not script:
                return 'none'
            return script.pop(0) if len(script) > 1 else script[0]

    def get(self, url: str, params: Optional[Dict[str, Any]] = None, **_kwargs: Any) -> requests.Response:
        token = self._token(url, params or {})
        with self._lock:
            self.calls.append((threading.current_thread().name, token, url))
        if self.latency and self.clock is not None:
            self.clock.sleep(self.latency)
        answer = self.next_answer(token)
        if isinstance(answer, int):
            return response(answer, headers={'Retry-After': self.retry_after} if answer == 429 and self.retry_after else None)
        record = self.records.get(token) if answer == 'ok' else None
        if '/paper/search/match' in url:
            return response(200, {'data': [record]}) if record else response(404, {'error': 'Title match not found'})
        if '/paper/search' in url:
            return response(200, {'data': [record] if record else []})
        return response(200, record) if record else response(404, {'error': 'Paper not found'})


class StubSource:
    """A non-S2 source answering from a title -> record table."""

    def __init__(self, name: str, records: Dict[str, Dict[str, Any]], latency: float = 0.0, clock: Any = None):
        self.name = name
        self.records = records
        self.latency = latency
        self.clock = clock
        self.calls: List[tuple] = []
        self._lock = threading.Lock()

    def verify_reference(self, reference: Dict[str, Any]):
        with self._lock:
            self.calls.append((threading.current_thread().name, reference.get('title')))
        if self.latency and self.clock is not None:
            self.clock.sleep(self.latency)
        record = self.records.get(reference.get('title'))
        if record is None:
            return None, [], None
        return json.loads(json.dumps(record)), [], record.get('url')


class StubArxiv(StubSource):
    def is_arxiv_reference(self, reference: Dict[str, Any]) -> bool:
        return 'arxiv.org/abs/' in (reference.get('url') or '')


def build_hybrid(session: FakeS2Session, crossref: Optional[StubSource] = None,
                 openalex: Optional[StubSource] = None, arxiv: Optional[StubArxiv] = None) -> EnhancedHybridReferenceChecker:
    s2 = NonArxivReferenceChecker(api_key='placeholder-key')
    session.headers.update(s2._session.headers)
    s2._session = session
    with patch.object(EnhancedHybridReferenceChecker, '_initialize_checker', return_value=None):
        hybrid = EnhancedHybridReferenceChecker(enable_openalex=False, enable_crossref=False, enable_arxiv_citation=False)
    for name in ('local_db', 'crossref', 'openalex', 'dblp', 'acl_anthology', 'paperclip', 'openreview',
                 'arxiv_citation', 'official_proceedings', 'institutional_reports', 'datacite', 'pubmed'):
        setattr(hybrid, name, None)
    hybrid.local_db_checkers = []
    hybrid.semantic_scholar = s2
    hybrid.crossref = crossref
    hybrid.openalex = openalex
    hybrid.arxiv_citation = arxiv
    return hybrid


def no_network(*_args: Any, **_kwargs: Any):
    """Stands in for ``requests.get`` (the Wikidata cross-check): unreachable."""
    raise requests.exceptions.ConnectionError('no network in tests')


def export_row(reference: Dict[str, Any], result: tuple, ref_index: int = 1) -> Dict[str, Any]:
    data, errors, url = result
    return rx.build_reference_row(CONTEXT, ref_index, reference, errors, url, data, reference.get('_source_trace'))


def without_s2(row: Dict[str, Any]) -> Dict[str, Any]:
    """The row without its timestamp and without Semantic Scholar's own answer."""
    row = dict(row)
    row.pop('checked_at', None)
    row['source_answers'] = '; '.join(
        part for part in (row.get('source_answers') or '').split('; ') if not part.startswith('semantic_scholar:')
    )
    row['sources_queried'] = [name for name in row.get('sources_queried') or [] if name != 'semantic_scholar']
    row['sources_failed'] = [item for item in row.get('sources_failed') or [] if item.get('name') != 'semantic_scholar']
    return json.loads(json.dumps(row, sort_keys=True, default=str))


# ---------------------------------------------------------------------------
# The fixed reference set
# ---------------------------------------------------------------------------

AUTHORS = ['Ann Author', 'Bob Writer']
VENUE = 'Journal of Examples'


def _crossref_record(title: str, doi: str) -> Dict[str, Any]:
    return {'title': title, 'authors': [{'name': name} for name in AUTHORS], 'year': 2021,
            'venue': VENUE, 'DOI': doi, 'externalIds': {'DOI': doi}, 'url': f'https://doi.org/{doi}'}


def fixed_set():
    """(references, s2 records, s2 scripts, crossref, openalex, arxiv records).

    alpha   S2 has it (no pause yet); Crossref has it too but is not asked.
    bravo   S2 answers 429 every time; Crossref has it.
    charlie S2 answers 429 every time; OpenAlex has it.
    delta   nobody has it: S2 answers "no match" (after the pause).
    echo    cited DOI, verified by Crossref before S2 is considered.
    foxtrot arXiv preprint: arXiv has it; S2 answers 429 every time.
    golf    only S2 has it, after one 429.
    hotel   S2 has it.
    """
    titles = {token: f'{token} effects of rate limits on example lookups' for token in
              ('alpha', 'bravo', 'charlie', 'delta', 'echo', 'foxtrot', 'golf', 'hotel')}
    references = []
    for token, title in titles.items():
        reference = {'title': title, 'authors': list(AUTHORS), 'year': 2021, 'venue': VENUE}
        if token == 'echo':
            reference['doi'] = '10.1000/echo'
        if token == 'foxtrot':
            reference['url'] = 'https://arxiv.org/abs/2101.00001'
            reference['venue'] = 'arXiv'
        references.append(reference)
    s2_records = {token: paper(token, titles[token], AUTHORS, 2021, VENUE, f'10.1000/{token}')
                  for token in ('alpha', 'golf', 'hotel')}
    scripts = {
        'alpha': ['ok'], 'bravo': [429], 'charlie': [429], 'delta': ['none'],
        'echo': ['none'], '2101.00001': [429], 'golf': [429, 'ok'], 'hotel': ['ok'],
    }
    crossref = {titles['alpha']: _crossref_record(titles['alpha'], '10.1000/alpha'),
                titles['bravo']: _crossref_record(titles['bravo'], '10.1000/bravo'),
                titles['echo']: _crossref_record(titles['echo'], '10.1000/echo')}
    openalex = {titles['charlie']: _crossref_record(titles['charlie'], '10.1000/charlie')}
    arxiv = {titles['foxtrot']: {'title': titles['foxtrot'], 'authors': [{'name': n} for n in AUTHORS],
                                 'year': 2021, 'venue': 'arXiv', 'externalIds': {'ArXiv': '2101.00001'},
                                 'url': 'https://arxiv.org/abs/2101.00001'}}
    return references, s2_records, scripts, crossref, openalex, arxiv


def run_fixed_set(clock: FakeClock) -> Dict[str, Any]:
    """Verify the fixed set one reference after another on *clock*.

    Returns ``{'rows': [...], 's2_requests': n}``; the rows are full research
    export rows (use :func:`without_s2` to compare them).
    """
    references, s2_records, scripts, crossref, openalex, arxiv = fixed_set()
    session = FakeS2Session(s2_records, scripts)
    hybrid = build_hybrid(session, StubSource('crossref', crossref), StubSource('openalex', openalex),
                          StubArxiv('arxiv_citation', arxiv))
    throttle = HostThrottle(clock=clock.time, sleep=clock.sleep)
    rows = []
    with patch.object(s2http, '_throttle', throttle), patch.object(s2http, '_sleep', clock.sleep), \
            patch('refchecker.checkers.enhanced_hybrid_checker.time.sleep', clock.sleep), \
            patch('requests.get', no_network):
        s2http.configure(None, None)
        for index, reference in enumerate(references, 1):
            reference = dict(reference)
            result = hybrid.verify_reference(reference)
            rows.append(export_row(reference, result, index))
    return {'rows': rows, 's2_requests': len(session.calls)}
