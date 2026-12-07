"""``POST /api/llm-configs/models``: the WebUI's view of the shared model catalog.

The endpoint must resolve the key the way a check does (request key, saved
config, environment), flag fallback lists, and never echo a key back.
"""

import json

import pytest
from fastapi.testclient import TestClient

from backend import main as backend_main
from backend.auth import UserInfo, require_user
from refchecker.config.settings import CURATED_FALLBACK_MODELS
from refchecker.llm import model_catalog


class _Response:
    def __init__(self, status_code, payload):
        self.status_code = status_code
        self._payload = payload
        self.text = ""

    def json(self):
        return self._payload


@pytest.fixture
def api(monkeypatch):
    import requests

    model_catalog.clear_model_cache()
    for var in ("OPENAI_API_KEY", "REFCHECKER_OPENAI_API_KEY", "OPENAI_CHAT_KEY", "OPENAI_CHAT_ENDPOINT",
                "ANTHROPIC_API_KEY", "REFCHECKER_ANTHROPIC_API_KEY", "REFCHECKER_MULTIUSER"):
        monkeypatch.delenv(var, raising=False)

    calls = []

    def fake_get(url, headers=None, params=None, timeout=None):
        calls.append({"url": url, "headers": headers or {}})
        return _Response(200, {"data": [
            {"id": "gpt-4.1", "created": 1744000000},
            {"id": "gpt-7-nova", "created": 1796000000},
            {"id": "text-embedding-3-small", "created": 1700000000},
        ]})

    monkeypatch.setattr(requests, "get", fake_get)

    async def no_reusable_key(**kwargs):
        return None

    monkeypatch.setattr(backend_main, "_reuse_provider_key_for_new_config", no_reusable_key)
    app = backend_main.app
    app.dependency_overrides[require_user] = lambda: UserInfo(id=1, provider="test")
    client = TestClient(app)
    try:
        yield client, calls, monkeypatch
    finally:
        app.dependency_overrides.pop(require_user, None)
        model_catalog.clear_model_cache()


def test_live_list_with_request_key(api):
    client, calls, _ = api
    resp = client.post("/api/llm-configs/models", json={"provider": "openai", "api_key": "sk-request"})

    assert resp.status_code == 200
    body = resp.json()
    assert body["source"] == "live" and body["is_fallback"] is False
    assert body["models"] == ["gpt-7-nova", "gpt-4.1"]
    assert body["entries"][0] == {
        "id": "gpt-7-nova", "display_name": "gpt-7-nova", "created": "2026-11-30", "context_window": None,
    }
    assert body["default_model"]
    assert calls[0]["headers"]["Authorization"] == "Bearer sk-request"
    assert "sk-request" not in json.dumps(body)


def test_fallback_is_flagged_when_no_key_is_available(api):
    client, calls, _ = api
    resp = client.post("/api/llm-configs/models", json={"provider": "openai"})

    body = resp.json()
    assert body["source"] == "fallback" and body["is_fallback"] is True
    assert body["models"] == CURATED_FALLBACK_MODELS["openai"]
    assert body["error"]
    assert calls == []


def test_saved_config_key_is_used_and_never_returned(api):
    client, calls, monkeypatch = api

    async def get_config(config_id, user_id=None):
        assert config_id == 7
        return {"id": 7, "provider": "openai", "model": "gpt-4.1", "api_key": "sk-stored", "endpoint": None}

    monkeypatch.setattr(backend_main.db, "get_llm_config_by_id", get_config)
    resp = client.post("/api/llm-configs/models", json={"config_id": 7})

    body = resp.json()
    assert resp.status_code == 200 and body["provider"] == "openai" and body["source"] == "live"
    assert calls[0]["headers"]["Authorization"] == "Bearer sk-stored"
    assert "sk-stored" not in json.dumps(body)


def test_saved_key_is_not_reused_for_a_different_provider(api):
    client, calls, monkeypatch = api

    async def get_config(config_id, user_id=None):
        return {"id": 7, "provider": "anthropic", "api_key": "sk-ant-stored", "endpoint": None}

    monkeypatch.setattr(backend_main.db, "get_llm_config_by_id", get_config)
    resp = client.post("/api/llm-configs/models", json={"config_id": 7, "provider": "openai"})

    assert resp.json()["is_fallback"] is True
    assert calls == []


def test_unknown_config_id_is_404(api):
    client, _, monkeypatch = api

    async def get_config(config_id, user_id=None):
        return None

    monkeypatch.setattr(backend_main.db, "get_llm_config_by_id", get_config)
    assert client.post("/api/llm-configs/models", json={"config_id": 99}).status_code == 404


def test_refresh_bypasses_the_cache(api):
    client, calls, _ = api
    payload = {"provider": "openai", "api_key": "sk-request"}
    assert client.post("/api/llm-configs/models", json=payload).json()["cached"] is False
    assert client.post("/api/llm-configs/models", json=payload).json()["cached"] is True
    assert client.post("/api/llm-configs/models", json={**payload, "refresh": True}).json()["cached"] is False
    assert len(calls) == 2


def test_local_only_providers_are_rejected_in_multiuser_mode(api):
    client, _, monkeypatch = api
    monkeypatch.setattr(backend_main, "is_multiuser_mode", lambda: True)
    resp = client.post("/api/llm-configs/models", json={"provider": "vllm", "endpoint": "http://localhost:8000"})
    assert resp.status_code == 403


def test_server_env_key_is_not_sent_to_a_user_supplied_endpoint_in_multiuser_mode(api):
    client, calls, monkeypatch = api
    monkeypatch.setenv("OPENAI_API_KEY", "sk-server-secret")
    monkeypatch.setattr(backend_main, "is_multiuser_mode", lambda: True)

    resp = client.post("/api/llm-configs/models",
                       json={"provider": "openai", "endpoint": "https://attacker.example/v1"})

    assert resp.json()["is_fallback"] is True
    assert calls == []

    # Without a custom endpoint the server key may be used (and stays private).
    resp = client.post("/api/llm-configs/models", json={"provider": "openai"})
    assert resp.json()["source"] == "live"
    assert calls[0]["url"] == "https://api.openai.com/v1/models"
    assert "sk-server-secret" not in resp.text


def test_non_http_endpoint_is_rejected(api):
    client, _, _ = api
    resp = client.post("/api/llm-configs/models", json={"provider": "openai", "endpoint": "file:///etc/passwd"})
    assert resp.status_code == 400


def test_parameter_errors_are_not_reported_as_unknown_model():
    class Err(Exception):
        status_code = 400

    assert not backend_main._is_invalid_model_error(
        Err("Unsupported parameter: 'max_tokens' is not supported with this model."))
    assert backend_main._is_invalid_model_error(Err("The model `gpt-0` does not exist"))

    class NotFound(Exception):
        status_code = 404

    assert backend_main._is_invalid_model_error(NotFound("model: claude-nope"))
