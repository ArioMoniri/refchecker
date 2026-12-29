"""A source that did not answer is not a verdict, so the library never replays it."""

import asyncio

import pytest

from backend.database import Database
from refchecker.claims.tiers import existence_row
from refchecker.core.reference_status import lookup_incomplete

WORK = {'title': 'A synthetic study of imaginary widgets', 'authors': ['Jane Roe'], 'year': 2020, 'doi': '10.5555/abc', 'venue': 'J Example Stud'}
FAILED = [
    {'error_type': 'unverified', 'error_details': 'Verification timed out'},
    {'error_type': 'unverified', 'error_details': 'No match. checker failures: Crossref: request timed out'},
    {'error_type': 'api_failure', 'error_details': 'HTTP 503'},
    {'error_type': 'check_failed', 'error_details': 'connection reset'},
]


@pytest.mark.parametrize('issue', FAILED)
def test_failed_lookup_is_asked_again_and_keeps_an_earlier_result(tmp_path, issue):
    async def run():
        db = Database(str(tmp_path / 'library.db'))
        await db.init_db()
        failed = {**WORK, 'status': 'unverified', 'errors': [issue]}
        assert await db.upsert_verified_reference(failed, check_id=1)
        assert await db.count_verified_references() == 1      # listed
        assert await db.lookup_verified_reference(WORK) is None  # not reused
        await db.upsert_verified_reference({**WORK, 'status': 'verified', 'errors': []}, check_id=2)
        await db.upsert_verified_reference(failed, check_id=3)
        row = await db.lookup_verified_reference(WORK)
        assert row['status'] == 'verified' and row['times_seen'] == 3
    asyncio.run(run())


def test_a_completed_search_is_still_reused():
    assert not lookup_incomplete({'errors': [{'error_type': 'unverified', 'error_details': 'Not found in any source'}]})
    assert not lookup_incomplete({'errors': [{'error_type': 'title', 'error_details': 'Task timed out: a synthetic title'}]})


def test_the_citation_check_does_not_call_a_timeout_a_missing_work():
    row = existence_row({**WORK, 'status': 'unverified', 'errors': [FAILED[0]]})
    assert row['reason'] == 'source_failed'
