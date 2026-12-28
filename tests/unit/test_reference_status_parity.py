"""A reference nobody checked must never read as verified, on any surface.

The cases are shared with web-ui/src/utils/referenceStatus.test.js, so the
history counters, the exported report and the web UI cannot drift apart.
"""
import asyncio
import json
from pathlib import Path

import aiosqlite
import pytest

from backend import export
from backend.database import (
    Database, _compute_reference_buckets_from_results, _get_effective_reference_status)

CASES = json.loads((Path(__file__).parents[1] / "fixtures" / "reference_status_cases.json").read_text())


@pytest.mark.parametrize("case", CASES, ids=lambda c: c["name"])
def test_status_matches_the_shared_cases(case):
    assert _get_effective_reference_status(dict(case["ref"]), True) == case["done"]
    assert _get_effective_reference_status(dict(case["ref"]), False) == case["running"]
    exported = export._effective_status(dict(case["ref"]))
    assert exported == {"hallucination": "hallucinated"}.get(case["done"], case["done"])


def _cancelled_run():
    return ([{"index": i, "title": f"Example study {i}", "status": "verified"} for i in range(1, 4)]
            + [{"index": i, "title": f"Example study {i}", "status": "cancelled"} for i in range(4, 11)])


def test_cancelled_references_are_not_processed_or_verified():
    buckets = _compute_reference_buckets_from_results(_cancelled_run(), True, stored_total_refs=10)
    assert (buckets["processed_refs"], buckets["total_refs"], buckets["refs_verified"]) == (3, 10, 3)


def test_report_names_references_without_a_result_and_does_not_score_them():
    model = export._model({"results": _cancelled_run()}, corrections=False, sections=None)
    assert model["stats"]["verified"] == 3
    assert model["stats"]["no_result"] == 7
    assert "7 of 10 have no result" in model["headline"]
    assert model["health"]["score"] == export.compute_health(3, 3, 0, 0, 0)["score"]
    text = export.serialize_check_to_markdown({"results": _cancelled_run()})
    assert text.count("`unchecked`") == 7


def test_report_health_uses_the_summary_the_app_shows():
    summary = {"totalRefs": 10, "references": {"verified": 3, "withoutResult": 7}}
    model = export._model({"results": _cancelled_run()}, corrections=False, sections=None, summary=summary)
    assert model["health"]["score"] == 100
    assert "7 of 10 have no result" in model["headline"]


def test_nothing_checked_has_no_score():
    refs = [{"index": 1, "status": "pending"}]
    assert export._model({"results": refs}, corrections=False, sections=None)["health"]["score"] is None


def test_editing_a_check_does_not_file_unverified_references_as_errors(tmp_path):
    refs = [
        {"index": 1, "status": "verified"},
        {"index": 2, "status": "unverified", "errors": [{"error_type": "unverified"}]},
        {"index": 3, "status": "error", "errors": [{"error_type": "author"}]},
    ]

    async def edit():
        db = Database(str(tmp_path / "history.db"))
        await db.init_db()
        check_id = await db.create_pending_check(
            paper_title="Example", paper_source="refs.bib", source_type="text")
        # A running check saves its own list, so it cannot be edited.
        assert not await db.replace_check_references(check_id, refs)
        await db.update_check_status(check_id, "completed")
        assert await db.replace_check_references(check_id, refs)
        async with aiosqlite.connect(db.db_path) as conn:
            cur = await conn.execute(
                "SELECT errors_count, unverified_count, refs_with_errors FROM check_history WHERE id = ?", (check_id,))
            return await cur.fetchone()

    assert asyncio.run(edit()) == (1, 1, 1)
