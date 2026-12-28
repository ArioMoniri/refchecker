"""Semantic Scholar pacing and retry (no network, no real sleeps).

Every Semantic Scholar request goes through one process-wide limiter (the
per-host throttle the NCBI fetchers share) and is retried on 429 / 5xx /
timeouts, honouring Retry-After. Only a request that fails on every attempt
is recorded as ``failed(...)``; one that recovers is an ordinary answer.
"""

import json
import random
import threading
from unittest.mock import patch

import pytest
import requests

from refchecker.checkers.enhanced_hybrid_checker import EnhancedHybridReferenceChecker
from refchecker.checkers.semantic_scholar import NonArxivReferenceChecker
from refchecker.core import bulk_pipeline
from refchecker.core import research_export as rx
from refchecker.utils import http_throttle, semantic_scholar_http as s2http
from refchecker.utils.http_throttle import HostThrottle, parse_retry_after, retry_delay
from refchecker.utils.semantic_scholar_http import S2RequestFailed, s2_request

CONTEXT = {'paper_id': 'doi:10.1000/citing', 'input_spec': 'doi:10.1000/citing', 'extraction_method': 'crossref_deposited'}
PAPER = {
    'paperId': 'abc123', 'title': 'A study of rate limited lookups in example systems',
    'authors': [{'name': 'Ann Author'}, {'name': 'Bob Writer'}], 'year': 2021,
    'venue': 'Journal of Examples', 'externalIds': {'DOI': '10.1000/s2-demo'},
    'url': 'https://www.semanticscholar.org/paper/abc123',
}
REFERENCE = {
    'title': 'A study of rate limited lookups in example systems',
    'authors': ['Ann Author', 'Bob Writer'], 'year': 2021, 'venue': 'Journal of Examples',
    'doi': '10.1000/s2-demo', 'type': 'non-arxiv',
}


class FakeClock:
    """Virtual time: sleeping advances it, nothing waits for real."""

    def __init__(self):
        self.now = 1000.0
        self.sleeps = []
        self._lock = threading.Lock()

    def time(self):
        with self._lock:
            return self.now

    def sleep(self, seconds):
        with self._lock:
            self.sleeps.append(seconds)
            self.now += seconds


def _response(status, payload=None, headers=None):
    response = requests.Response()
    response.status_code = status
    response._content = json.dumps(payload if payload is not None else {}).encode()
    response.headers['Content-Type'] = 'application/json'
    for key, value in (headers or {}).items():
        response.headers[key] = value
    return response


class ScriptedSession:
    """Answers per endpoint from a script; the last answer repeats."""

    def __init__(self, script, default=None):
        self.headers = {}
        self.script = {key: list(value) for key, value in script.items()}
        self.default = default or _response(404)
        self.calls = []
        self._lock = threading.Lock()

    def _answer(self, url):
        with self._lock:
            self.calls.append(url)
            for key, answers in self.script.items():
                if key in url:
                    answer = answers.pop(0) if len(answers) > 1 else answers[0]
                    break
            else:
                answer = self.default
        if isinstance(answer, Exception):
            raise answer
        return answer

    def get(self, url, **_kwargs):
        return self._answer(url)

    def post(self, url, **_kwargs):
        return self._answer(url)


@pytest.fixture
def clock(monkeypatch):
    fake = FakeClock()
    throttle = HostThrottle(clock=fake.time, sleep=fake.sleep)
    monkeypatch.setattr(s2http, '_throttle', throttle)
    monkeypatch.setattr(s2http, '_sleep', fake.sleep)
    fake.throttle = throttle
    return fake


# ---------------------------------------------------------------------------
# The limiter
# ---------------------------------------------------------------------------

def test_limiter_spaces_requests_from_many_threads(monkeypatch):
    """Twelve threads at once still get one request per interval, in total."""
    waits = []
    lock = threading.Lock()

    def record(seconds):
        with lock:
            waits.append(seconds)

    # A frozen clock: each thread's wait is exactly the slot it was given.
    monkeypatch.setattr(s2http, '_throttle', HostThrottle(clock=lambda: 1000.0, sleep=record))
    s2http.configure(rps=2.0)

    class Session:
        def get(self, url, **_kwargs):
            return _response(200, {'data': []})

    session = Session()
    barrier = threading.Barrier(12)

    def worker():
        barrier.wait()
        s2_request(session, 'GET', 'https://api.semanticscholar.org/graph/v1/paper/search', has_key=True)

    threads = [threading.Thread(target=worker) for _ in range(12)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    # However the threads interleave, the slots are 0.5 s apart: the first
    # request goes at once, the others wait 0.5, 1.0, ... 5.5 s.
    assert sorted(round(delay, 6) for delay in waits) == [round(0.5 * i, 6) for i in range(1, 12)]


def test_default_rate_depends_on_the_key_and_is_configurable(monkeypatch):
    monkeypatch.delenv('REFCHECKER_S2_RPS', raising=False)
    s2http.configure(None, None)
    assert s2http.min_interval(True) == pytest.approx(1.0)
    assert s2http.min_interval(False) == pytest.approx(2.0)
    assert s2http.max_attempts() == 6
    monkeypatch.setenv('REFCHECKER_S2_RPS', '0.25')
    assert s2http.min_interval(True) == pytest.approx(4.0)
    s2http.configure(rps=3, max_attempts=2)
    assert s2http.min_interval(False) == pytest.approx(1 / 3)
    assert s2http.max_attempts() == 2
    with pytest.raises(ValueError):
        s2http.configure(rps=0)
    with pytest.raises(ValueError):
        s2http.configure(max_attempts=0)


def test_semantic_scholar_shares_the_per_host_throttle_with_ncbi():
    from refchecker.checkers import pubmed
    from refchecker.core import corpus
    s2http_module = __import__('refchecker.utils.semantic_scholar_http', fromlist=['x'])
    # Production wiring (the test fixture swaps in a private instance).
    assert corpus._THROTTLE is http_throttle.HOST_THROTTLE
    assert pubmed._shared_throttle() is http_throttle.HOST_THROTTLE
    assert s2http_module.HOST_THROTTLE is http_throttle.HOST_THROTTLE


# ---------------------------------------------------------------------------
# Retry rules
# ---------------------------------------------------------------------------

def test_retry_after_is_honoured(clock):
    session = ScriptedSession({'paper/': [_response(429, headers={'Retry-After': '7'}), _response(200, PAPER)]})
    response = s2_request(session, 'GET', 'https://api.semanticscholar.org/graph/v1/paper/DOI:10.1000/x', has_key=True)
    assert response.status_code == 200
    assert len(session.calls) == 2
    # The second request waited the 7 seconds the server asked for (not 1 s).
    assert clock.sleeps == [pytest.approx(7.0)]


def test_retry_after_as_http_date():
    assert parse_retry_after('Wed, 21 Oct 2015 07:28:00 GMT', now=1445412470.0) == pytest.approx(10.0)
    assert parse_retry_after('soon') is None
    assert retry_delay(3, '120', cap=60) == 60


def test_exponential_backoff_with_jitter_without_retry_after(clock):
    class TopOfRange:
        @staticmethod
        def random():
            return 1.0

    session = ScriptedSession({'paper/': [_response(503), _response(503), _response(503), _response(200, PAPER)]})
    response = s2_request(session, 'GET', 'https://api.semanticscholar.org/graph/v1/paper/x', has_key=True,
                          rng=TopOfRange())
    assert response.status_code == 200
    # 1, 2, 4 s: base 1 s doubled per attempt (jitter at the top of its range).
    assert clock.sleeps == [pytest.approx(1.0), pytest.approx(2.0), pytest.approx(4.0)]
    # Jitter draws between half and all of the ceiling.
    assert all(2.0 <= retry_delay(2, rng=random.Random(seed)) <= 4.0 for seed in range(20))


def test_timeouts_are_retried(clock):
    session = ScriptedSession({'paper/': [requests.exceptions.ReadTimeout('slow'), _response(200, PAPER)]})
    assert s2_request(session, 'GET', 'https://api.semanticscholar.org/graph/v1/paper/x', has_key=True).status_code == 200


@pytest.mark.parametrize('answer,reason', [
    (_response(429), 'rate_limited'),
    (_response(502), 'server_error'),
    (requests.exceptions.ConnectTimeout('down'), 'timeout'),
])
def test_exhausted_attempts_raise_the_failure_reason(clock, answer, reason):
    session = ScriptedSession({'paper/': [answer]})
    with pytest.raises(S2RequestFailed) as info:
        s2_request(session, 'GET', 'https://api.semanticscholar.org/graph/v1/paper/x', has_key=True)
    assert info.value.reason == reason
    assert len(session.calls) == 6


# ---------------------------------------------------------------------------
# Through the checker and the hybrid: source_answers
# ---------------------------------------------------------------------------

def _hybrid_with(session):
    s2 = NonArxivReferenceChecker(api_key='placeholder-key')
    session.headers.update(s2._session.headers)
    s2._session = session
    with patch.object(EnhancedHybridReferenceChecker, '_initialize_checker', return_value=None):
        hybrid = EnhancedHybridReferenceChecker(enable_openalex=False, enable_crossref=False, enable_arxiv_citation=False)
    for name in ('local_db', 'crossref', 'openalex', 'dblp', 'acl_anthology', 'paperclip', 'openreview',
                 'arxiv_citation', 'official_proceedings', 'institutional_reports', 'datacite', 'pubmed'):
        setattr(hybrid, name, None)
    hybrid.semantic_scholar = s2
    return hybrid


def _verify(hybrid, reference=REFERENCE):
    reference = dict(reference)
    with patch('refchecker.checkers.enhanced_hybrid_checker.time.sleep'):
        data, errors, url = hybrid.verify_reference(reference)
    trace = reference['_source_trace']
    row = rx.build_reference_row(CONTEXT, 1, reference, errors, url, data, trace)
    return row, data


def test_success_after_a_few_429s_is_a_match_not_a_failure(clock):
    session = ScriptedSession({'DOI:': [_response(429), _response(429), _response(429, headers={'Retry-After': '2'}),
                                        _response(200, PAPER)]})
    row, data = _verify(_hybrid_with(session))
    assert data is not None
    assert row['outcome'] == 'verified'
    assert row['source_answers'] == 'semantic_scholar:matched'
    assert row['sources_failed'] == []


def test_negative_answer_after_429s_is_negative(clock):
    session = ScriptedSession({
        'DOI:': [_response(429), _response(404)],
        'search/match': [_response(429), _response(404)],
        'paper/search': [_response(429), _response(200, {'data': []})],
    })
    row, data = _verify(_hybrid_with(session))
    assert data is None
    assert row['source_answers'] == 'semantic_scholar:negative'
    assert row['outcome'] == 'not_found'


def test_exhausted_retries_are_failed_rate_limited(clock):
    session = ScriptedSession({'api.semanticscholar.org': [_response(429)]})
    hybrid = _hybrid_with(session)
    row, data = _verify(hybrid)
    assert data is None
    assert 'semantic_scholar:failed(rate_limited)' in row['source_answers']
    assert row['outcome'] == 'indeterminate'
    assert hybrid.api_stats['semantic_scholar']['throttled'] >= 1
    # The checker stops after the first exhausted request: no title, author
    # or raw-text searches deepen the rate limit. The first 429 makes the
    # lookup yield to the pause (1 request) so other sources can answer;
    # none does, so it is asked again and waits (6 attempts), then the
    # hybrid's one retry round of the same request (6).
    assert len(session.calls) == 13


def test_exhausted_server_errors_are_failed_server_error(clock):
    session = ScriptedSession({'api.semanticscholar.org': [_response(503)]})
    row, _data = _verify(_hybrid_with(session))
    assert 'semantic_scholar:failed(server_error)' in row['source_answers']


def test_failed_search_is_not_cached_as_no_results(clock, tmp_path):
    session = ScriptedSession({'paper/search': [_response(429)]})
    s2 = NonArxivReferenceChecker()
    s2._session = session
    s2.cache_dir = str(tmp_path)
    assert s2.search_paper('a title that cannot be searched now') == []
    assert s2._api_failed and s2._failure_reason == 'rate_limited'
    session.script['paper/search'] = [_response(200, {'data': [PAPER]})]
    assert s2.search_paper('a title that cannot be searched now') == [PAPER]


# ---------------------------------------------------------------------------
# The batch endpoint (bulk pre-resolution)
# ---------------------------------------------------------------------------

ARXIV_REFERENCES = [
    {'title': 'Imaginary shunts', 'url': 'https://arxiv.org/abs/2101.00001'}, {'title': 'Invented rivers', 'doi': '10.48550/arXiv.2101.00002'},
    {'title': 'A journal article', 'doi': '10.5555/journal'},
]


def _batch_client(script):
    calls = []

    class Session:
        headers = {}

        @staticmethod
        def post(url, **kwargs):
            calls.append((url, kwargs['json']['ids']))
            return script(len(calls))

        @staticmethod
        def get(url, **_kwargs):
            calls.append((url, None))
            return _response(404)

    s2 = NonArxivReferenceChecker()
    s2._session = Session()
    return s2, calls


def test_batch_endpoint_is_paced_and_retried(clock):
    s2, calls = _batch_client(lambda n: _response(429, headers={'Retry-After': '3'}) if n < 3 else _response(200, [PAPER, None]))
    checker = type('Checker', (), {'non_arxiv_checker': type('Hybrid', (), {'semantic_scholar': s2})})
    assert bulk_pipeline._batch_prefetch_ss_metadata(ARXIV_REFERENCES, checker, bulk_pipeline.BulkVerificationCache()) == 1
    assert len(calls) == 3 and calls[0][0].endswith('/paper/batch') and clock.sleeps.count(pytest.approx(3.0)) == 2
    # A publication DOI is Crossref's to answer.
    assert calls[0][1] == ['ARXIV:2101.00001', 'DOI:10.48550/arXiv.2101.00002']
    assert s2.get_paper_by_arxiv_id('2101.00001v2')['title'] == PAPER['title'] and len(calls) == 3
    # An id without a record is asked for on its own.
    assert s2.get_paper_by_doi('10.48550/arXiv.2101.00002') is None and len(calls) == 4


def test_a_failed_batch_leaves_the_lookups_to_the_references(clock):
    s2, calls = _batch_client(lambda _n: _response(429))
    assert s2.prefetch_papers(ARXIV_REFERENCES) == 0 and len(calls) == 6
    assert not s2._memo and not s2._api_failed
