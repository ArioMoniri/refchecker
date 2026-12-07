"""GET /api/update returns the shared update-check result (python channel),
honours the admin-only ``update_check`` setting and never hangs or errors."""

import time

import pytest
from fastapi.testclient import TestClient

from backend import main as backend_main
from refchecker.utils import update_check as uc


@pytest.fixture
def client(monkeypatch, tmp_path):
    for var in ("REFCHECKER_NO_UPDATE_CHECK", "CI", "REFCHECKER_UPDATE_REPO"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("REFCHECKER_CACHE_DIR", str(tmp_path))
    monkeypatch.setenv("REFCHECKER_DEPLOYMENT", "docker")
    settings = {}

    async def fake_get_setting(key, decrypt=True):
        return settings.get(key)

    async def fake_set_setting(key, value):
        settings[key] = value
        return True

    monkeypatch.setattr(backend_main.db, "get_setting", fake_get_setting)
    monkeypatch.setattr(backend_main.db, "set_setting", fake_set_setting)
    # Other test modules reload backend.auth / backend.main, so take the
    # dependency and user class from the live module, not an import-time copy.
    UserInfo = backend_main.UserInfo
    user = {"u": UserInfo(id=1, provider="test", is_admin=False)}
    backend_main.app.dependency_overrides[backend_main.require_user] = lambda: user["u"]
    c = TestClient(backend_main.app)
    c.settings = settings
    c.user = user
    c.UserInfo = UserInfo
    try:
        yield c
    finally:
        backend_main.app.dependency_overrides.clear()


def _releases(monkeypatch, payload):
    calls = []

    def fake(url, timeout):
        calls.append(url)
        if isinstance(payload, Exception):
            raise payload
        return payload

    monkeypatch.setattr(uc, "_http_get_json", fake)
    return calls


def test_update_available(client, monkeypatch):
    _releases(monkeypatch, [{
        "tag_name": "v99.1.0", "body": "- new stuff", "published_at": "2026-12-01T00:00:00Z",
        "html_url": "https://github.com/markrussinovich/refchecker/releases/tag/v99.1.0",
    }])
    r = client.get("/api/update")
    assert r.status_code == 200
    body = r.json()
    assert body["update_available"] is True
    assert body["latest"] == "99.1.0"
    assert body["current"] == backend_main.__version__
    assert body["notes_markdown"] == "- new stuff"
    assert body["channel"] == "python"
    assert body["install_method"] == "docker"
    assert body["upgrade_commands"] == ["docker pull ghcr.io/markrussinovich/refchecker:latest"]
    assert body["enabled"] is True


def test_network_failure_is_not_an_error_response(client, monkeypatch):
    _releases(monkeypatch, ConnectionError("offline"))
    r = client.get("/api/update")
    assert r.status_code == 200
    assert r.json()["update_available"] is False
    assert r.json()["error"]


def test_admin_disabled_setting_skips_network(client, monkeypatch):
    calls = _releases(monkeypatch, [{"tag_name": "v99.1.0"}])
    client.settings["update_check"] = "disabled"
    body = client.get("/api/update").json()
    assert body["update_available"] is False
    assert body["enabled"] is False
    assert calls == []


def test_endpoint_bounded_by_timeout(client, monkeypatch):
    monkeypatch.setattr(backend_main, "UPDATE_CHECK_TIMEOUT_SECONDS", 0.2)

    def slow(*a, **kw):
        time.sleep(3)
        return {}

    monkeypatch.setattr(uc, "check_for_update", slow)
    t0 = time.monotonic()
    body = client.get("/api/update").json()
    assert time.monotonic() - t0 < 2.5
    assert body["update_available"] is False
    assert "timed out" in body["error"]


def test_only_admins_can_change_update_check_setting(client):
    r = client.put("/api/settings/update_check", json={"value": "disabled"})
    assert r.status_code == 403
    client.user["u"] = client.UserInfo(id=1, provider="test", is_admin=True)
    r = client.put("/api/settings/update_check", json={"value": "disabled"})
    assert r.status_code == 200
    assert client.settings["update_check"] == "disabled"
    r = client.put("/api/settings/update_check", json={"value": "bogus"})
    assert r.status_code == 400
