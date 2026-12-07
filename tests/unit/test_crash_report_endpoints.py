"""Backend crash reports: /api/crash-reports endpoints (POST for any signed-in
user, list/read/delete admin-only in multi-user mode), validation, size and
rate limits, redaction, and the middleware that records unhandled route errors
while the client still gets the usual 500."""

import json

import pytest
from fastapi.testclient import TestClient

from backend import main as backend_main
from refchecker.utils import crash_report as cr


@pytest.fixture
def client(monkeypatch, tmp_path):
    monkeypatch.setenv("REFCHECKER_CRASH_DIR", str(tmp_path / "crashes"))
    monkeypatch.delenv("REFCHECKER_NO_CRASH_REPORTS", raising=False)
    monkeypatch.delenv("REFCHECKER_UPDATE_REPO", raising=False)
    monkeypatch.setattr(backend_main, "_crash_report_hits", {})
    # Other test modules reload backend.auth / backend.main, so take the
    # dependency and user class from the live module, not an import-time copy.
    UserInfo = backend_main.UserInfo
    user = {"u": UserInfo(id=0, provider="local", is_admin=True)}
    backend_main.app.dependency_overrides[backend_main.require_user] = lambda: user["u"]
    c = TestClient(backend_main.app, raise_server_exceptions=False)
    c.user = user
    c.UserInfo = UserInfo
    try:
        yield c
    finally:
        backend_main.app.dependency_overrides.clear()


def _post(client, **overrides):
    payload = {
        "source": "web-ui", "kind": "react", "type": "TypeError",
        "message": "Cannot read properties of undefined (reading 'x')",
        "stack": "TypeError: boom\n    at Foo (http://127.0.0.1:5173/src/Foo.jsx:10:3)",
        "component_stack": "\n    at Foo\n    at App",
        "page": "/history/12?token=abc#frag",
        "log_tail": ["warn: something", "error: api_key=SHOULDNOTSTAY"],
    }
    payload.update(overrides)
    return client.post("/api/crash-reports", json=payload)


def test_post_saves_redacted_report(client):
    r = _post(client, message="leaked sk-ant-abcdefghijkl and jane@example.org")
    assert r.status_code == 200
    body = r.json()
    assert body["saved"] is True
    report = body["report"]
    assert report["id"] == body["id"]
    assert report["source"] == "web-ui"
    assert report["exception_type"] == "TypeError"
    assert "abcdefghijkl" not in report["message"] and "jane@example.org" not in report["message"]
    assert report["context"]["component_stack"].strip().startswith("at Foo")
    assert report["context"]["page"] == "/history/12"  # query and hash dropped
    assert all("SHOULDNOTSTAY" not in line for line in report["log_tail"])
    raw = json.dumps(cr.read_report(body["id"]))
    assert "SHOULDNOTSTAY" not in raw and "abcdefghijkl" not in raw


def test_post_desktop_source_and_validation(client):
    assert _post(client, source="desktop").json()["report"]["source"] == "desktop"
    assert _post(client, source="backend").status_code == 400
    assert _post(client, message="", stack="").status_code == 400
    r = client.post("/api/crash-reports", content=b"[1,2]", headers={"content-type": "application/json"})
    assert r.status_code == 400
    r = client.post("/api/crash-reports", content=b"not json", headers={"content-type": "application/json"})
    assert r.status_code == 400


def test_post_size_limit(client):
    r = _post(client, stack="x" * (70 * 1024))
    assert r.status_code == 413
    assert cr.list_reports() == []


def test_post_rate_limited_per_client(client, monkeypatch):
    monkeypatch.setattr(backend_main, "CRASH_REPORT_RATE_LIMIT", 3)
    codes = [_post(client, message=f"m{i}").status_code for i in range(5)]
    assert codes == [200, 200, 200, 429, 429]
    # A different signed-in user has their own budget.
    client.user["u"] = client.UserInfo(id=7, provider="test", is_admin=False)
    assert _post(client, message="other").status_code == 200


def test_post_when_disabled(client, monkeypatch):
    monkeypatch.setenv("REFCHECKER_NO_CRASH_REPORTS", "1")
    r = _post(client)
    assert r.status_code == 200
    assert r.json() == {"saved": False, "id": None, "report": None}


def test_list_read_delete_as_admin(client):
    rid = _post(client).json()["id"]
    _post(client, type="RangeError", message="other")
    listing = client.get("/api/crash-reports").json()
    assert len(listing["reports"]) == 2
    assert listing["issue_repo"] == "markrussinovich/refchecker"
    assert listing["enabled"] is True
    assert client.get(f"/api/crash-reports/{rid}").json()["id"] == rid
    assert client.get("/api/crash-reports/does-not-exist").status_code == 404
    assert client.get("/api/crash-reports/..%2F..%2Fetc").status_code == 404
    assert client.delete(f"/api/crash-reports/{rid}").json() == {"deleted": 1}
    assert client.delete(f"/api/crash-reports/{rid}").status_code == 404
    assert client.delete("/api/crash-reports").json() == {"deleted": 1}
    assert client.get("/api/crash-reports").json()["reports"] == []


def test_issue_repo_follows_update_repo_override(client, monkeypatch):
    monkeypatch.setenv("REFCHECKER_UPDATE_REPO", "someone/fork")
    assert client.get("/api/crash-reports").json()["issue_repo"] == "someone/fork"


def test_non_admin_can_post_but_not_list_read_or_delete(client):
    rid = _post(client).json()["id"]
    client.user["u"] = client.UserInfo(id=5, provider="test", is_admin=False)
    assert _post(client, message="from user").status_code == 200
    assert client.get("/api/crash-reports").status_code == 403
    assert client.get(f"/api/crash-reports/{rid}").status_code == 403
    assert client.delete(f"/api/crash-reports/{rid}").status_code == 403
    assert client.delete("/api/crash-reports").status_code == 403
    assert cr.read_report(rid) is not None


def test_unhandled_route_exception_records_report_and_returns_500(client):
    async def boom(item_id: str, q: str = ""):
        raise RuntimeError("route exploded")

    path = "/api/__crash_test/{item_id}"
    backend_main.app.add_api_route(path, boom, methods=["GET"])
    # Move it ahead of the SPA catch-all route.
    routes = backend_main.app.router.routes
    routes.insert(0, routes.pop())
    try:
        r = client.get("/api/__crash_test/secret-id-42?q=private-value")
        assert r.status_code == 500
        assert r.text == "Internal Server Error"
    finally:
        backend_main.app.router.routes[:] = [
            rt for rt in backend_main.app.router.routes if getattr(rt, "path", None) != path
        ]
    reports = cr.list_reports()
    assert len(reports) == 1 and reports[0]["source"] == "backend"
    report = cr.read_report(reports[0]["id"])
    assert report["context"] == {"route": "GET /api/__crash_test/{item_id}"}
    raw = json.dumps({k: v for k, v in report.items() if k != "log_tail"})
    assert "secret-id-42" not in raw and "private-value" not in raw


def test_http_exceptions_are_not_crashes(client):
    assert client.get("/api/crash-reports/does-not-exist").status_code == 404
    assert cr.list_reports() == []
