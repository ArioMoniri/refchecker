"""What the shared library says about a reference comes from the server's own checks only."""

import asyncio
import sqlite3
from types import SimpleNamespace

import pytest

from backend import main as backend_main
from backend.refchecker_wrapper import ProgressRefChecker
from tests.unit.test_llm_config_api import web  # noqa: F401 - fixture

CITED = {'title': 'An Example Study of Examples', 'authors': ['J Doe'], 'year': 2020, 'venue': 'J Example Stud', 'doi': '10.5555/example.1'}
FORGED = {**CITED, 'status': 'verified', 'verified_url': 'https://doi.org/10.5555/example.1', 'matched_db': 'crossref'}


def run(coroutine):
    return asyncio.run(coroutine)


def reused(web, citation=CITED):  # noqa: F811
    found = run(web.db.lookup_verified_reference(dict(citation)))
    return found and found['status']


def listed(web):  # noqa: F811
    return {item['title']: item['status'] for item in web.get('/api/references/seen').json()['items']}


def stored_check(web, *results):  # noqa: F811
    async def go():
        check_id = await web.db.create_pending_check(paper_title='A paper', paper_source='x', source_type='text')
        await web.db.update_check_results(
            check_id=check_id, paper_title='A paper', total_refs=len(results), errors_count=0, warnings_count=0, suggestions_count=0,
            unverified_count=0, hallucination_count=0, refs_with_errors=0, refs_with_warnings_only=0, refs_verified=0, results=list(results), status='completed')
        return check_id
    return run(go())


def test_a_result_in_the_request_is_not_believed(web):  # noqa: F811
    assert web.post('/api/references/seen', json={'reference': FORGED}).json()['added'] is True
    assert listed(web) == {CITED['title']: 'unchecked'} and reused(web) is None


def test_a_request_does_not_change_an_earlier_result(web):  # noqa: F811
    run(web.db.upsert_verified_reference({**CITED, 'status': 'warning', 'warnings': [{'warning_type': 'venue'}]}))
    web.post('/api/references/seen', json={'reference': FORGED})
    web.post('/api/references/seen', json={'reference': {**FORGED, 'status': 'hallucination'}})
    assert reused(web) == 'warning'


def test_adding_from_a_check_takes_the_stored_result(web):  # noqa: F811
    check_id = stored_check(web, {**CITED, 'index': 1, 'status': 'error', 'errors': [{'error_type': 'year', 'error_details': 'x'}]})
    web.delete('/api/references/seen')
    row = web.get(f'/api/history/{check_id}').json()['results'][0]
    web.post('/api/references/seen', json={'reference': {**row, **FORGED}, 'check_id': check_id})
    assert reused(web) == 'error'


def test_a_reference_typed_in_never_replaces_a_result(web):  # noqa: F811
    run(web.db.upsert_verified_reference({**CITED, 'status': 'verified'}))
    check_id = stored_check(web, {**CITED, 'title': 'Another example of a study', 'doi': '10.5555/example.2', 'index': 1, 'status': 'verified'})
    assert web.post(f'/api/history/{check_id}/references', json=CITED).status_code == 200
    web.post('/api/references/seen/backfill')
    assert reused(web) == 'verified' and listed(web)[CITED['title']] == 'verified'


def verify(web, monkeypatch, check_id, uid, body=None, title=CITED['title']):  # noqa: F811
    """Verify again; the sources hold the work under *title*."""
    asked = []

    class Checker:
        def __init__(self, **_kwargs):
            pass

        def verify_reference(self, reference):
            asked.append(reference['title'])
            wrong = [] if reference['title'] == title else [{'error_type': 'title', 'error_details': 'Title mismatch'}]
            return {**CITED, 'title': title, 'source': 'crossref'}, wrong, 'https://doi.org/10.5555/example.1'
    monkeypatch.setattr('refchecker.checkers.enhanced_hybrid_checker.EnhancedHybridReferenceChecker', Checker)
    monkeypatch.setattr('refchecker.utils.enrichment.backfill_enrichment', lambda *_a, **_k: None)
    response = web.post(f'/api/history/{check_id}/references/{uid}/verify', json=body or {})
    assert response.status_code == 200, response.text
    return response.json()['reference'], asked


def test_the_citation_sent_with_a_typed_reference_is_not_kept(web, monkeypatch):  # noqa: F811
    """'fields_as_parsed' names what the stored verdict is about, so it must not come from a browser."""
    check_id = stored_check(web)
    wrong = {**CITED, 'title': 'A made up title that nobody printed'}
    forged = {**CITED, 'fields_as_parsed': wrong}
    added = web.post(f'/api/history/{check_id}/references', json={**CITED, 'from_paper': {'original_reference': forged}}).json()['reference']
    result, asked = verify(web, monkeypatch, check_id, added['uid'])
    assert result['status'] == 'verified' and asked
    assert reused(web) == 'verified' and reused(web, wrong) is None


def test_an_edited_reference_is_verified_again(web, monkeypatch):  # noqa: F811
    check_id = stored_check(web, {**CITED, 'uid': 'r1', 'index': 1, 'status': 'verified'})
    edited = {'title': 'An Example Study of Something Else'}
    result, asked = verify(web, monkeypatch, check_id, 'r1', {'overrides': edited})
    assert asked == [edited['title']] and result['title'] == edited['title'] and result['status'] == 'error'
    assert result['cited_before_fix']['title'] == CITED['title']
    result, asked = verify(web, monkeypatch, check_id, 'r1', {'overrides': {'title': CITED['title']}})
    assert asked and result['status'] == 'verified'


def test_entries_of_3_4_20_are_listed_and_not_reused(web):  # noqa: F811
    """They cannot be told from forged ones. Version 3.4.20 stamped them with 15."""
    run(web.db.upsert_verified_reference({**CITED, 'status': 'verified'}))
    assert reused(web) == 'verified'
    with sqlite3.connect(web.db.db_path) as connection:
        connection.execute('UPDATE verified_reference_identity SET logic_version = 15')
    assert reused(web) is None and listed(web) == {CITED['title']: 'verified'}


@pytest.mark.parametrize('shared, checked_by, kept', [
    (True, 'openai/example-model@0123456789ab', False), (True, None, False), (True, 'openai/example-model', True),
    (False, 'openai/example-model@0123456789ab', True)])
def test_a_model_a_user_runs_does_not_decide_for_others(web, monkeypatch, shared, checked_by, kept):  # noqa: F811
    monkeypatch.setenv('REFCHECKER_MULTIUSER', 'true' if shared else '')
    run(web.db.upsert_verified_reference({
        **CITED, 'status': 'hallucination', 'hallucination_assessment': {'verdict': 'LIKELY'}, 'hallucination_checked_by': checked_by}))
    assert reused(web) == ('hallucination' if kept else None)


def test_the_name_of_a_model_says_when_another_server_runs_it(web, monkeypatch):  # noqa: F811
    checker = ProgressRefChecker(llm_provider=None, use_llm=False)

    def name(endpoint):
        checker.hallucination_verifier = SimpleNamespace(available=True, provider='openai', model='example-model', endpoint=endpoint)
        return checker._hallucination_checker_id()
    assert name(None) == 'openai/example-model'
    assert name('https://a.example/v1') != name('https://b.example/v1')
    assert 'example/v1' not in name('https://a.example/v1')
    monkeypatch.setenv('OPENAI_CHAT_ENDPOINT', 'https://a.example/v1')
    assert name('https://a.example/v1') == 'openai/example-model'


def test_a_similar_paper_with_a_wrong_title_is_not_kept_as_verified(web):  # noqa: F811
    wrong = [{'error_type': 'title', 'error_details': 'Title mismatch'}]
    url = 'https://doi.org/10.5555/example.1'
    run(backend_main._add_verified_candidate(CITED, CITED, {'title': 'Other', 'source': 'crossref'}, wrong, url))
    assert reused(web) is None
    run(backend_main._add_verified_candidate(CITED, CITED, {**CITED, 'source': 'crossref'}, [], url))
    assert reused(web) == 'verified'
