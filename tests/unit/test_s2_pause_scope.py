"""A Semantic Scholar 429 pause holds back Semantic Scholar only.

After a 429 every Semantic Scholar request waits (the limit is per client),
but a worker thread does not sleep in that pause while Crossref, OpenAlex,
arXiv or PubMed could answer for its reference: the other sources are asked
first, Semantic Scholar is recorded as ``skipped(rate_limit_pause)`` when one
of them verifies the reference, and asked again (waiting this time) when
none does. Lookups that would only enrich an already verified reference are
not sent during a pause. No network, no real sleeps.
"""

import json
import os
import threading

import pytest
import requests

from refchecker.checkers.semantic_scholar import NonArxivReferenceChecker
from refchecker.utils import enrichment, semantic_scholar_http as s2http
from refchecker.utils.http_throttle import HostThrottle
from refchecker.utils.semantic_scholar_http import S2_HOST, S2Paused, s2_request, yield_to_pause

from tests.unit import _s2_pause_scenario as sc

AUTHORS = sc.AUTHORS
VENUE = sc.VENUE
FIXTURE = os.path.join(os.path.dirname(__file__), '..', 'fixtures', 's2_pause_scope_before_rows.json')


@pytest.fixture(autouse=True)
def default_s2_settings(monkeypatch):
    """Every test starts (and leaves) the process-wide S2 settings at their defaults."""
    monkeypatch.delenv('REFCHECKER_S2_RPS', raising=False)
    monkeypatch.delenv('REFCHECKER_S2_MAX_ATTEMPTS', raising=False)
    s2http.configure(None, None)
    yield
    s2http.configure(None, None)


@pytest.fixture
def clock(monkeypatch):
    fake = sc.FakeClock()
    fake.throttle = HostThrottle(clock=fake.time, sleep=fake.sleep)
    monkeypatch.setattr(s2http, '_throttle', fake.throttle)
    monkeypatch.setattr(s2http, '_sleep', fake.sleep)
    monkeypatch.setattr('refchecker.checkers.enhanced_hybrid_checker.time.sleep', fake.sleep)
    monkeypatch.setattr(requests, 'get', sc.no_network)
    return fake


def _title(token):
    return f'{token} effects of rate limits on example lookups'


def _reference(token, **extra):
    reference = {'title': _title(token), 'authors': list(AUTHORS), 'year': 2021, 'venue': VENUE}
    reference.update(extra)
    return reference


def _record(token):
    return sc._crossref_record(_title(token), f'10.1000/{token}')


def _verify(hybrid, reference):
    reference = dict(reference)
    result = hybrid.verify_reference(reference)
    return sc.export_row(reference, result), result


# ---------------------------------------------------------------------------
# The throttle: the pause is per host, and nothing is sent while it lasts
# ---------------------------------------------------------------------------

def test_a_semantic_scholar_pause_does_not_delay_other_hosts(clock):
    clock.throttle.defer(S2_HOST, 30)
    assert clock.throttle.pause_remaining(S2_HOST) == pytest.approx(30)
    assert clock.throttle.pause_remaining('api.crossref.org') == 0
    assert clock.throttle.wait('api.crossref.org', 0.1) == 0
    assert clock.throttle.wait('api.openalex.org', 0.1) == 0
    assert clock.sleeps == []


def test_a_slot_reserved_before_a_pause_is_not_used_inside_it(clock):
    """A thread already waiting for its slot when another thread gets a 429
    does not fire inside the new pause (it used to, and drew another 429)."""
    throttle = clock.throttle
    throttle.wait(S2_HOST, 1.0)  # next free slot: now + 1
    paused = []

    def sleep_and_meanwhile_pause(seconds):
        clock.sleep(seconds)
        if not paused:
            paused.append(True)
            throttle.defer(S2_HOST, 30)  # another thread got a 429 meanwhile

    throttle.sleep = sleep_and_meanwhile_pause
    start = clock.time()
    throttle.wait(S2_HOST, 1.0)
    # Woke at +1, saw the pause that began at +1, waited until +31.
    assert clock.time() - start == pytest.approx(31.0)


def test_a_yielding_request_does_not_wait_out_the_pause(clock):
    clock.throttle.defer(S2_HOST, 30)
    session = sc.FakeS2Session({}, {'x': ['ok']})
    with pytest.raises(S2Paused) as info:
        s2_request(session, 'GET', 'https://api.semanticscholar.org/graph/v1/paper/x', has_key=True,
                   yield_on_pause=True)
    assert info.value.reason == 'rate_limit_pause'
    assert session.calls == [] and clock.sleeps == []
    # A 429 the request gets itself pauses everyone, and it yields too.
    clock.throttle.reset()
    session = sc.FakeS2Session({}, {'x': [429, 'ok']})
    with yield_to_pause(), pytest.raises(S2Paused):
        s2_request(session, 'GET', 'https://api.semanticscholar.org/graph/v1/paper/x', has_key=True)
    assert len(session.calls) == 1
    assert clock.throttle.pause_remaining(S2_HOST) == pytest.approx(20)


# ---------------------------------------------------------------------------
# (a) Another thread's non-S2 lookup does not wait for the S2 pause
# ---------------------------------------------------------------------------

def test_other_sources_answer_on_another_thread_while_s2_is_paused(monkeypatch):
    frozen = 1000.0
    a_sleeping = threading.Event()
    release_a = threading.Event()
    sleeps = []

    def sleep(seconds):
        name = threading.current_thread().name
        sleeps.append((name, seconds))
        if name == 'worker-a':
            a_sleeping.set()
            assert release_a.wait(10), 'test did not release worker-a'

    throttle = HostThrottle(clock=lambda: frozen, sleep=sleep)
    monkeypatch.setattr(s2http, '_throttle', throttle)
    monkeypatch.setattr(s2http, '_sleep', sleep)
    monkeypatch.setattr('refchecker.checkers.enhanced_hybrid_checker.time.sleep', sleep)
    monkeypatch.setattr(requests, 'get', sc.no_network)

    records = {'alpha': sc.paper('alpha', _title('alpha'), AUTHORS, 2021, VENUE, '10.1000/alpha')}
    session = sc.FakeS2Session(records, {'alpha': [429, 'ok'], 'bravo': ['ok']}, retry_after='30')
    crossref = sc.StubSource('crossref', {_title('bravo'): _record('bravo')})
    openalex = sc.StubSource('openalex', {})
    hybrid = sc.build_hybrid(session, crossref, openalex)

    out = {}
    worker_a = threading.Thread(
        target=lambda: out.setdefault('a', _verify(hybrid, _reference('alpha'))), name='worker-a')
    worker_a.start()
    try:
        # worker-a got a 429 for a reference only S2 has: it is now waiting
        # out the 30 s pause inside its Semantic Scholar request.
        assert a_sleeping.wait(10)
        assert throttle.pause_remaining(S2_HOST) == pytest.approx(30)

        # Meanwhile this thread verifies another reference through Crossref.
        row_b, (data_b, _errors, _url) = _verify(hybrid, _reference('bravo'))
        assert worker_a.is_alive(), 'worker-a should still be in the pause'
    finally:
        release_a.set()
        worker_a.join(10)

    assert data_b is not None and row_b['matched_source'] == 'CrossRef'
    assert 'semantic_scholar:skipped(rate_limit_pause)' in row_b['source_answers']
    assert 'semantic_scholar' not in row_b['sources_queried']
    assert row_b['n_sources_negative'] == 1  # openalex only; the skip is not negative
    assert not any(token == 'bravo' for _name, token, _url in session.calls)
    # Only worker-a ever slept; this thread did not wait for the pause at all.
    assert [name for name, _seconds in sleeps] == ['worker-a']

    # (c) worker-a's reference is decided by Semantic Scholar once it answers.
    row_a, (data_a, _errors, _url) = out['a']
    assert data_a is not None and row_a['matched_source'] == 'Semantic Scholar'
    assert row_a['source_answers'].startswith('semantic_scholar:matched')


# ---------------------------------------------------------------------------
# (b) No S2 enrichment lookup for an already verified reference in a pause
# ---------------------------------------------------------------------------

def test_arxiv_verified_reference_does_not_wait_for_s2(clock):
    clock.throttle.defer(S2_HOST, 45)
    title = _title('foxtrot')
    arxiv = sc.StubArxiv('arxiv_citation', {title: {
        'title': title, 'authors': [{'name': n} for n in AUTHORS], 'year': 2021, 'venue': 'arXiv',
        'externalIds': {'ArXiv': '2101.00001'}, 'url': 'https://arxiv.org/abs/2101.00001'}})
    session = sc.FakeS2Session({}, {'2101.00001': ['ok']})
    hybrid = sc.build_hybrid(session, arxiv=arxiv)
    row, (data, _errors, _url) = _verify(hybrid, _reference('foxtrot', url='https://arxiv.org/abs/2101.00001'))
    assert data is not None and row['matched_source'] == 'ArXiv'
    assert row['source_answers'] == 'arxiv_citation:matched; semantic_scholar:skipped(rate_limit_pause)'
    assert row['sources_failed'] == [] and row['n_sources_negative'] == 0
    assert session.calls == [] and clock.sleeps == []


def test_s2_record_top_up_is_not_sent_during_a_pause(clock):
    sparse = {'paperId': 's2-alpha', 'title': _title('alpha')}
    full = sc.paper('alpha', _title('alpha'), AUTHORS, 2021, VENUE, '10.1000/alpha')
    session = sc.FakeS2Session({'s2-alpha': full}, {'s2-alpha': ['ok']})
    s2 = NonArxivReferenceChecker(api_key='placeholder-key')
    s2._session = session

    clock.throttle.defer(S2_HOST, 30)
    assert s2._enrich_matched_paper(dict(sparse)) == sparse
    assert session.calls == [] and clock.sleeps == []
    assert not s2._api_failed  # a skipped top-up never fails the lookup

    clock.throttle.reset()
    topped = s2._enrich_matched_paper(dict(sparse))
    assert topped['abstract'] == 'An abstract.' and topped['citationCount'] == 3
    assert len(session.calls) == 1


def test_enrichment_backfill_does_not_call_s2_during_a_pause(clock, monkeypatch):
    calls = []
    monkeypatch.setattr(requests, 'get', lambda url, **kwargs: calls.append(url) or sc.response(
        200, {'citationCount': 5, 'tldr': {'text': 'A summary.'}}))
    monkeypatch.setattr(enrichment, '_fetch_openalex_by_doi', lambda doi: {'cited_by_count': 4})
    monkeypatch.setattr(enrichment, '_fetch_crossref_by_doi', lambda doi: {})
    monkeypatch.setattr(enrichment, '_BACKFILL_CACHE', {})

    clock.throttle.defer(S2_HOST, 30)
    verified = {'title': 'x', 'doi': '10.1000/backfill'}
    enrichment.backfill_enrichment(verified)
    assert calls == [] and clock.sleeps == []
    assert verified['cited_by_count'] == 4 and 'tldr' not in verified
    # Not cached without Semantic Scholar's fields: a later call can fill them.
    assert '10.1000/backfill' not in enrichment._BACKFILL_CACHE

    clock.throttle.reset()
    verified = {'title': 'x', 'doi': '10.1000/backfill'}
    enrichment.backfill_enrichment(verified)
    assert len(calls) == 1 and 'semanticscholar.org' in calls[0]
    assert verified['tldr'] == {'text': 'A summary.'} and verified['citationCount'] == 5


# ---------------------------------------------------------------------------
# (c) An unverified reference still waits for S2 and retries
# ---------------------------------------------------------------------------

def test_unverified_reference_waits_and_retries_s2_until_it_answers(clock):
    clock.throttle.defer(S2_HOST, 25)
    records = {'golf': sc.paper('golf', _title('golf'), AUTHORS, 2021, VENUE, '10.1000/golf')}
    session = sc.FakeS2Session(records, {'golf': [429, 429, 'ok']}, retry_after='10')
    hybrid = sc.build_hybrid(session, sc.StubSource('crossref', {}), sc.StubSource('openalex', {}))
    row, (data, _errors, _url) = _verify(hybrid, _reference('golf'))
    assert data is not None and row['matched_source'] == 'Semantic Scholar'
    assert row['outcome'] == 'verified'
    assert row['source_answers'] == 'semantic_scholar:matched; crossref:negative; openalex:negative'
    # Nothing sent in the pause; then two 429s and a match, waiting each time.
    assert len(session.calls) == 3
    assert [seconds for _name, seconds in clock.sleeps] == [pytest.approx(25), pytest.approx(10), pytest.approx(10)]


def test_unverified_reference_that_s2_cannot_answer_is_failed_not_skipped(clock):
    clock.throttle.defer(S2_HOST, 5)
    session = sc.FakeS2Session({}, {'delta': [429]}, retry_after='5')
    hybrid = sc.build_hybrid(session, sc.StubSource('crossref', {}), sc.StubSource('openalex', {}))
    row, (data, _errors, _url) = _verify(hybrid, _reference('delta'))
    assert data is None
    assert row['outcome'] == 'indeterminate'
    assert 'semantic_scholar:failed(rate_limited)' in row['source_answers']
    assert 'skipped' not in row['source_answers']


# ---------------------------------------------------------------------------
# (d) Verdicts and outcomes unchanged on a fixed mocked set
# ---------------------------------------------------------------------------

def test_fixed_set_rows_match_the_rows_before_the_change(clock):
    with open(FIXTURE, encoding='utf-8') as handle:
        before = json.load(handle)
    out = sc.run_fixed_set(sc.FakeClock())
    after = [sc.without_s2(row) for row in out['rows']]
    assert len(after) == len(before['rows'])

    # Schema 4 only added descriptive columns: compare the columns the
    # fixture has, with the schema version it was written under.
    by_title = {}
    for row in after:
        kept = {key: value for key, value in row.items() if key in before['rows'][0]}
        kept['schema_version'] = before['rows'][0]['schema_version']
        by_title[row['ref_title']] = kept
    for old in before['rows']:
        new = by_title[old['ref_title']]
        if old['ref_title'].startswith('golf'):
            # golf: only Semantic Scholar has it, and its first request got
            # the 429. Crossref and OpenAlex were asked during the pause, so
            # their real "no match" answers are recorded as well; Semantic
            # Scholar then answered and decided it, exactly as before.
            extra = {'source_answers', 'sources_queried', 'n_sources_negative', 'n_sources_negative_counted'}
            assert {k: v for k, v in new.items() if k not in extra} == {k: v for k, v in old.items() if k not in extra}
            assert new['source_answers'] == 'crossref:negative; openalex:negative'
            continue
        assert new == old, old['ref_title']

    full = {row['ref_title'].split()[0]: row for row in out['rows']}
    for token in ('bravo', 'charlie', 'foxtrot'):
        assert 'semantic_scholar:skipped(rate_limit_pause)' in full[token]['source_answers']
    # Fewer Semantic Scholar requests than before (each exhausted lookup
    # used to send all of its attempts).
    assert out['s2_requests'] < before['s2_requests']


# ---------------------------------------------------------------------------
# Settings do not leak between runs (or tests)
# ---------------------------------------------------------------------------

def test_a_rejected_setting_leaves_the_previous_ones():
    s2http.configure(rps=3, max_attempts=2)
    with pytest.raises(ValueError):
        s2http.configure(max_attempts=0)
    assert s2http.max_attempts() == 2
    assert s2http.min_interval(True) == pytest.approx(1 / 3)
