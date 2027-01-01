"""Structured-source fetches ride out short outages before failing a paper.

A reference list fetched from Crossref, OpenAlex or PubMed Central used to
give up after three attempts and about seven seconds, so a short burst of
429s or 5xx failed the whole paper as source_unavailable. Requests now make
six attempts with jittered exponential back-off (honouring Retry-After), and
the failure names what went wrong.
"""
import pytest

from refchecker.core import corpus
from refchecker.core.corpus import SourceUnavailable


class _Response:
    def __init__(self, status_code, headers=None):
        self.status_code = status_code
        self.headers = headers or {}
        self.text = ''

    def json(self):
        return {}


class _Session:
    def __init__(self, outcomes):
        self.outcomes = list(outcomes)
        self.calls = 0

    def get(self, url, params=None, headers=None, timeout=None):
        self.calls += 1
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


@pytest.fixture
def waits(monkeypatch):
    recorded = []
    monkeypatch.setattr(corpus, '_sleep', recorded.append)
    monkeypatch.setattr(corpus._THROTTLE, 'defer', lambda *_args: None)
    monkeypatch.delenv('REFCHECKER_SOURCE_MAX_ATTEMPTS', raising=False)
    return recorded


URL = 'https://api.crossref.org/works/10.1000/example.2020.001'


def test_recovers_after_several_server_errors(waits):
    session = _Session([_Response(503), _Response(503), _Response(429), _Response(502), _Response(200)])
    response = corpus._http_get(URL, session=session)
    assert response.status_code == 200
    assert session.calls == 5 and len(waits) == 4
    # Exponential back-off from 2 s with jitter: each wait is between half and all of 2, 4, 8, 16 s.
    for attempt, wait in enumerate(waits):
        assert 2.0 * 2 ** attempt * 0.5 <= wait <= 2.0 * 2 ** attempt


def test_waits_long_enough_to_outlast_a_short_outage(waits):
    session = _Session([_Response(503)] * 5 + [_Response(200)])
    corpus._http_get(URL, session=session)
    # Five jittered waits from 2 s: at least 31 s in total, far beyond the old ~7 s.
    assert sum(waits) >= 31.0


def test_honours_retry_after(waits, monkeypatch):
    held_back = []
    monkeypatch.setattr(corpus._THROTTLE, 'defer', lambda host, seconds: held_back.append((host, seconds)))
    session = _Session([_Response(429, {'Retry-After': '45'}), _Response(429, {'Retry-After': '240'}), _Response(200)])
    assert corpus._http_get(URL, session=session).status_code == 200
    assert waits == [45.0, 240.0]
    assert held_back == [('api.crossref.org', 45.0), ('api.crossref.org', 240.0)]  # for every thread


def test_a_very_long_retry_after_ends_the_attempts(waits):
    session = _Session([_Response(429, {'Retry-After': '3600'})])
    with pytest.raises(SourceUnavailable, match='HTTP 429, retry after 3600 s after 1 attempt') as refused:
        corpus._http_get(URL, session=session)
    assert refused.value.rate_limited and waits == []


def test_gives_up_after_six_attempts_and_names_the_failure(waits):
    session = _Session([_Response(503)] * 6)
    with pytest.raises(SourceUnavailable, match=r'api\.crossref\.org: HTTP 503 after 6 attempt\(s\)'):
        corpus._http_get(URL, session=session)
    assert session.calls == 6
    assert len(waits) == 5  # no pointless wait after the last attempt


def test_timeouts_are_retried_and_reported_as_timeouts(waits):
    import requests
    session = _Session([requests.exceptions.ReadTimeout('slow')] * 6)
    with pytest.raises(SourceUnavailable, match=r'timeout \(ReadTimeout\) after 6 attempt'):
        corpus._http_get(URL, session=session)


def test_attempts_can_be_configured(waits, monkeypatch):
    monkeypatch.setenv('REFCHECKER_SOURCE_MAX_ATTEMPTS', '2')
    session = _Session([_Response(500), _Response(500)])
    with pytest.raises(SourceUnavailable, match='after 2 attempt'):
        corpus._http_get(URL, session=session)
    assert session.calls == 2 and len(waits) == 1


def test_a_404_is_an_answer_not_a_retry(waits):
    session = _Session([_Response(404)])
    assert corpus._http_get(URL, session=session).status_code == 404
    assert session.calls == 1 and waits == []


def test_only_429s_are_reported_as_rate_limited(waits, monkeypatch):
    monkeypatch.setenv('REFCHECKER_SOURCE_MAX_ATTEMPTS', '3')
    with pytest.raises(SourceUnavailable) as throttled:
        corpus._http_get(URL, session=_Session([_Response(429)] * 3))
    assert throttled.value.rate_limited is True

    with pytest.raises(SourceUnavailable) as mixed:
        corpus._http_get(URL, session=_Session([_Response(429), _Response(503), _Response(429)]))
    assert mixed.value.rate_limited is False
