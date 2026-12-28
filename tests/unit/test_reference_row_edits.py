"""Row actions must change the reference they were asked to change."""
import asyncio

import pytest


@pytest.fixture
def client(monkeypatch):
    from fastapi.testclient import TestClient
    from backend import main as backend_main
    from backend.auth import UserInfo, require_user

    backend_main.app.dependency_overrides[require_user] = lambda: UserInfo(id=1, provider="test")
    stored = {"refs": [
        {"index": i, "title": f"Example study {i}", "authors": ["Jane Roe"], "year": 2000 + i, "status": "warning"}
        for i in range(1, 6)
    ]}

    async def get_refs(check_id, user_id=None):
        await asyncio.sleep(0)
        return [dict(r) for r in stored["refs"]]

    async def replace(check_id, refs, user_id=None):
        await asyncio.sleep(0)
        stored["refs"] = [dict(r) for r in refs]
        return True

    async def upsert(ref):
        return None

    async def no_key(_value):
        return None

    monkeypatch.setattr(backend_main.db, "get_check_references", get_refs)
    monkeypatch.setattr(backend_main.db, "replace_check_references", replace)
    monkeypatch.setattr(backend_main.db, "upsert_verified_reference", upsert)
    monkeypatch.setattr(backend_main, "_resolve_semantic_scholar_api_key", no_key)
    try:
        yield TestClient(backend_main.app), stored, backend_main
    finally:
        backend_main.app.dependency_overrides.clear()


def _titles(stored):
    return [r["title"][-1] for r in stored["refs"]]


def test_remove_takes_the_servers_own_number(client):
    api, stored, _ = client
    assert api.delete("/api/history/7/references/4").status_code == 200
    assert _titles(stored) == ["1", "2", "3", "5"]
    # Numbers are kept after a removal: 5 is now the fourth row.
    assert api.delete("/api/history/7/references/5").status_code == 200
    assert _titles(stored) == ["1", "2", "3"]


def test_an_explicit_position_is_never_read_as_a_number(client):
    api, stored, main = client
    assert api.delete("/api/history/7/references/pos:3").status_code == 200
    assert _titles(stored) == ["1", "2", "3", "5"]
    assert main._find_ref_index(stored["refs"], "pos:9") is None
    assert main._find_ref_index(stored["refs"], "pos:x") is None


class _Checker:
    """Stands in for the network checker; the slow one lets edits overlap."""
    def __init__(self, **_kwargs):
        pass

    def verify_reference(self, ref):
        import time
        time.sleep(0.05)
        return {"title": ref["title"], "source": "Example index"}, [], "https://example.org/x"


def test_parallel_verifications_do_not_overwrite_each_other(client, monkeypatch):
    api, stored, main = client
    import refchecker.checkers.enhanced_hybrid_checker as hybrid
    monkeypatch.setattr(hybrid, "EnhancedHybridReferenceChecker", _Checker)

    async def miss(_ref):
        return None
    monkeypatch.setattr(main.db, "lookup_verified_reference", miss)

    from backend.auth import UserInfo
    user = UserInfo(id=1, provider="test")

    async def all_at_once():
        await asyncio.gather(*(main.verify_single_reference(7, str(i), None, user) for i in range(1, 6)))
    asyncio.run(all_at_once())
    assert [r["status"] for r in stored["refs"]] == ["verified"] * 5


def test_a_corrected_reference_is_checked_again_not_read_from_the_cache(client, monkeypatch):
    api, stored, main = client
    import refchecker.checkers.enhanced_hybrid_checker as hybrid
    monkeypatch.setattr(hybrid, "EnhancedHybridReferenceChecker", _Checker)
    stale = {"title": "Example study 2", "venue": "Wrong venue", "status": "warning",
             "warnings": [{"error_type": "venue"}], "verified_title": "Example study 2"}

    async def hit(_ref):
        return {"result": dict(stale)}
    monkeypatch.setattr(main.db, "lookup_verified_reference", hit)

    body = {"overrides": {"venue": "J Example Stud"}}
    res = api.post("/api/history/7/references/2/verify", json=body).json()
    assert res["from_cache"] is False
    assert res["reference"]["venue"] == "J Example Stud"
    assert res["reference"]["status"] == "verified"
    assert stored["refs"][1]["venue"] == "J Example Stud"
    # Without an edit the cache still answers.
    assert api.post("/api/history/7/references/2/verify").json()["from_cache"] is True
