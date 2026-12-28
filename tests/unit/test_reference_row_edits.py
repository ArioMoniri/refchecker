"""Row actions must change the reference they were asked to change."""
import asyncio
import json
import threading

import aiosqlite
import pytest


CHECK = 1


def _ref(i, **extra):
    return {"index": i, "title": f"Example study {i}", "authors": ["Jane Roe"], "year": 2000 + i,
            "status": "warning", **extra}


class _Stored:
    """One check in a real database with the full schema, read as it is on disk."""
    def __init__(self, db):
        self.db = db

    def write(self, refs):
        async def run():
            async with aiosqlite.connect(self.db.db_path) as conn:
                await conn.execute("DELETE FROM check_history")
                await conn.execute(
                    "INSERT INTO check_history (id, paper_title, paper_source, source_type, results_json, status, user_id) "
                    "VALUES (?, 'Example', 'refs.bib', 'text', ?, 'completed', 1)", (CHECK, json.dumps(refs)))
                await conn.commit()
        asyncio.run(run())

    def raw(self):
        async def run():
            async with aiosqlite.connect(self.db.db_path) as conn:
                cur = await conn.execute("SELECT results_json FROM check_history WHERE id = ?", (CHECK,))
                return json.loads((await cur.fetchone())[0])
        return asyncio.run(run())

    def titles(self):
        return [r["title"][-1] for r in self.raw()]


class _Checker:
    """Stands in for the network checker. ``gate`` holds its answer back."""
    gate = started = None

    def __init__(self, **_kwargs):
        pass

    def verify_reference(self, ref):
        if _Checker.gate:
            _Checker.started.set()
            assert _Checker.gate.wait(10)
        return {"title": ref["title"], "source": "Example index"}, [], "https://example.org/x"


@pytest.fixture
def client(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient
    from backend import main as backend_main
    from backend.auth import UserInfo, require_user
    import refchecker.checkers.enhanced_hybrid_checker as hybrid

    async def no_key(_value):
        return None

    monkeypatch.setattr(backend_main.db, "db_path", str(tmp_path / "history.db"))
    asyncio.run(backend_main.db.init_db())
    monkeypatch.setattr(backend_main, "_resolve_semantic_scholar_api_key", no_key)
    monkeypatch.setattr(hybrid, "EnhancedHybridReferenceChecker", _Checker)
    monkeypatch.setattr("refchecker.utils.enrichment.backfill_enrichment", lambda *_a, **_k: None)
    backend_main.app.dependency_overrides[require_user] = lambda: UserInfo(id=1, provider="test")
    stored = _Stored(backend_main.db)
    stored.write([_ref(i) for i in range(1, 6)])
    try:
        yield TestClient(backend_main.app), stored, backend_main
    finally:
        backend_main.app.dependency_overrides.clear()


URL = f"/api/history/{CHECK}/references"


def _uids(api):
    return {r["title"][-1]: r["uid"] for r in api.get(f"/api/history/{CHECK}").json()["results"]}


def _during_verify(api, ref_id, action, body=None):
    """Run ``action`` while a verify of ``ref_id`` waits for its sources."""
    _Checker.gate, _Checker.started = threading.Event(), threading.Event()
    answer = {}
    thread = threading.Thread(target=lambda: answer.update(res=api.post(f"{URL}/{ref_id}/verify", json=body or {})))
    try:
        thread.start()
        assert _Checker.started.wait(10)
        gate, _Checker.gate = _Checker.gate, None
        try:
            action()
        finally:
            gate.set()
        thread.join(20)
    finally:
        _Checker.gate = None
    return answer["res"]


def test_remove_takes_the_servers_own_number(client):
    api, stored, _ = client
    assert api.delete(f"{URL}/4").status_code == 200
    assert stored.titles() == ["1", "2", "3", "5"]
    # Numbers are kept after a removal: 5 is now the fourth row.
    assert api.delete(f"{URL}/5").status_code == 200
    assert stored.titles() == ["1", "2", "3"]


def test_the_number_of_a_removed_reference_is_not_read_as_a_position(client):
    api, stored, _ = client
    assert api.delete(f"{URL}/2").status_code == 200
    assert api.delete(f"{URL}/2").status_code == 404
    assert stored.titles() == ["1", "3", "4", "5"]


def test_an_explicit_position_is_never_read_as_a_number(client):
    api, stored, main = client
    assert api.delete(f"{URL}/pos:3").status_code == 200
    assert stored.titles() == ["1", "2", "3", "5"]
    assert main._find_ref_index(stored.raw(), "pos:9") is None
    assert main._find_ref_index(stored.raw(), "pos:x") is None


def test_a_check_stored_without_ids_gets_lasting_ones(client):
    api, stored, _ = client
    assert not any("uid" in r for r in stored.raw())
    before = _uids(api)
    assert len(set(before.values())) == 5
    assert _uids(api) == before
    assert api.delete(f"{URL}/{before['1']}").status_code == 200
    assert api.post(f"{URL}/{before['4']}/verify").status_code == 200
    assert _uids(api) == {k: v for k, v in before.items() if k != "1"}
    assert {r["title"][-1]: r["uid"] for r in stored.raw()} == _uids(api)


def test_removing_a_reference_during_its_verify_stores_no_result(client):
    api, stored, _ = client
    uid = _uids(api)["4"]
    res = _during_verify(api, uid, lambda: api.delete(f"{URL}/{uid}"))
    assert res.status_code == 409
    assert "removed while it was being checked" in res.json()["detail"]
    assert [(r["index"], r["title"][-1], r["status"]) for r in stored.raw()] == [
        (1, "1", "warning"), (2, "2", "warning"), (3, "3", "warning"), (5, "5", "warning")]


def test_an_insert_that_renumbers_during_a_verify_does_not_move_the_result(client):
    api, stored, _ = client
    uids = _uids(api)
    for n in "12":
        api.delete(f"{URL}/{uids[n]}")

    def undo():
        body = {"title": "Example study 2", "authors": ["Jane Roe"], "year": 2002, "insert_at_index": 1, "uid": uids["2"]}
        assert api.post(URL, json=body).json()["reference"]["uid"] == uids["2"]
    # Asked for by number, as an older page would.
    res = _during_verify(api, "4", undo, {"overrides": {"year": 1999}})
    assert res.status_code == 200
    assert [(r["index"], r["title"][-1], r["uid"], r["year"], r["status"]) for r in stored.raw()] == [
        (1, "3", uids["3"], 2003, "warning"),
        (2, "2", uids["2"], 2002, "pending"),
        (3, "4", uids["4"], 1999, "verified"),
        (4, "5", uids["5"], 2005, "warning"),
    ]


def test_an_id_already_in_the_list_is_not_given_twice(client):
    api, stored, _ = client
    uid = _uids(api)["1"]
    assert api.post(URL, json={"title": "Another study", "uid": uid}).status_code == 200
    assert len({r["uid"] for r in stored.raw()}) == 6


def test_parallel_edits_do_not_overwrite_each_other(client):
    _, stored, main = client
    from backend.auth import UserInfo
    user = UserInfo(id=1, provider="test")

    async def all_at_once():
        await asyncio.gather(
            *(main.verify_single_reference(CHECK, str(i), None, user) for i in range(1, 5)),
            main.remove_reference_from_check(CHECK, "5", user),
            main.add_reference_to_check(CHECK, main._AddReferenceRequest(title="Example study 6"), user),
        )
    asyncio.run(all_at_once())
    assert stored.titles() == ["1", "2", "3", "4", "6"]
    assert [r["status"] for r in stored.raw()] == ["verified"] * 4 + ["pending"]


def test_an_older_answer_does_not_undo_a_correction_of_the_same_reference(client):
    api, stored, _ = client
    uid = _uids(api)["2"]
    res = _during_verify(api, uid, lambda: api.post(f"{URL}/{uid}/verify", json={"overrides": {"year": 1998}}))
    assert res.status_code == 409
    assert "changed while it was being checked" in res.json()["detail"]
    assert stored.raw()[1]["year"] == 1998


def test_the_cited_values_stay_beside_a_correction_until_they_are_restored(client):
    api, stored, _ = client
    fixed = {"title": "Example study 2", "authors": ["Jane Roe"], "year": 1998, "venue": "", "doi": "", "arxiv_id": ""}
    for year in (1998, 1997):
        api.post(f"{URL}/2/verify", json={"overrides": {**fixed, "year": year}})
        assert stored.raw()[1]["cited_before_fix"]["year"] == 2002
    api.post(f"{URL}/2/verify")
    assert stored.raw()[1]["cited_before_fix"]["year"] == 2002
    api.post(f"{URL}/2/verify", json={"overrides": {**fixed, "year": 2002}})
    assert stored.raw()[1]["year"] == 2002
    assert "cited_before_fix" not in stored.raw()[1]


def test_a_corrected_reference_is_checked_again_not_read_from_the_cache(client):
    api, stored, main = client
    asyncio.run(main.db.upsert_verified_reference(
        _ref(2, uid="r9", venue="Wrong venue", verified_title="Example study 2", warnings=[{"error_type": "venue"}])))
    # The library holds this work as another paper cited it: not this citation.
    assert api.post(f"{URL}/2/verify").json()["from_cache"] is False
    assert stored.raw()[1].get("venue") is None

    res = api.post(f"{URL}/2/verify", json={"overrides": {"venue": "J Example Stud"}}).json()
    assert res["from_cache"] is False
    assert res["reference"]["venue"] == "J Example Stud"
    assert res["reference"]["status"] == "verified"
    assert stored.raw()[1]["venue"] == "J Example Stud"
    # Every checked reference is in the library with this very result, so an
    # answer from there would make "Re-verify" do nothing.
    again = api.post(f"{URL}/2/verify").json()
    assert again["from_cache"] is False
    assert (again["reference"]["uid"], again["reference"]["index"]) == ("r2", 2)


def test_a_reference_just_added_may_take_its_first_result_from_the_library(client):
    api, stored, main = client
    known = {"title": "Example study 9", "year": 2009, "authors": ["Jane Roe"]}
    asyncio.run(main.db.upsert_verified_reference({**known, "status": "verified", "verified_title": "Example study 9"}))
    uid = api.post(URL, json=known).json()["reference"]["uid"]
    assert api.post(f"{URL}/{uid}/verify").json()["from_cache"] is True


@pytest.mark.parametrize("found, edit, status, kept", [
    (False, None, "hallucination", True),
    (False, {"title": "Another study"}, "unverified", False),
    (True, None, "verified", False),
])
def test_a_likely_hallucination_is_kept_until_the_work_is_found_or_the_citation_changes(client, monkeypatch, found, edit, status, kept):
    api, stored, _ = client
    stored.write([_ref(1, status="hallucination", hallucination_assessment={"verdict": "LIKELY"})])
    answer = ({"title": "Example study 1", "source": "Example index"}, [], "https://example.org/x") if found else (
        None, [{"error_type": "unverified", "error_details": "Paper not found by any checker"}], None)
    monkeypatch.setattr(_Checker, "verify_reference", lambda self, ref: answer)
    row = api.post(f"{URL}/1/verify", json={"overrides": edit}).json()["reference"]
    assert row["status"] == status
    assert bool(row.get("hallucination_assessment")) is kept


def test_ids_reach_neither_the_shared_library_nor_an_export(client):
    api, _, main = client
    api.post(f"{URL}/2/verify", json={"overrides": {"year": 1998}})
    row = asyncio.run(main.db.lookup_verified_reference({"title": "Example study 2", "year": 1998}))
    assert "uid" not in row["result"] and "cited_before_fix" not in row["result"]
    from backend import export
    check = api.get(f"/api/history/{CHECK}").json()
    without = {**check, "results": [{k: v for k, v in r.items() if k not in ("uid", "cited_before_fix")} for r in check["results"]]}
    assert export.serialize_check_to_html(check) == export.serialize_check_to_html(without)


def test_a_reference_checked_again_keeps_the_details_of_a_full_check(client, monkeypatch):
    from refchecker.claims.tiers import existence_row

    api, stored, _ = client
    record = {"title": "Example study 2", "doi": "10.5555/two", "_matched_database": "Example index"}
    hint = [{"info_type": "url", "info_details": "Reference could include arXiv URL: https://example.org/two"}]
    monkeypatch.setattr(_Checker, "verify_reference", lambda self, ref: (dict(record), hint, "https://example.org/x"))
    row = api.post(f"{URL}/2/verify").json()["reference"]
    assert (row["status"], row["matched_database"]) == ("suggestion", "Example index")
    assert row["suggestions"] == [{"suggestion_type": "url", "suggestion_details": hint[0]["info_details"]}]
    assert {"type": "doi", "url": "https://doi.org/10.5555/two"} in row["authoritative_urls"]
    assert existence_row(stored.raw()[1])["tier"] == "minor"

    nothing = [{"error_type": "unverified", "error_details": "Verification timed out"}]
    monkeypatch.setattr(_Checker, "verify_reference", lambda self, ref: (None, nothing, None))
    row = api.post(f"{URL}/3/verify").json()["reference"]
    assert (row["status"], row["errors"][0]["error_details"]) == ("unverified", "Verification timed out")
    assert row["suggestions"] == [] and row["matched_database"] is None
