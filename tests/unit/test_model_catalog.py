"""Live model discovery: listing, normalization, filtering, caching, fallback.

Every provider's models endpoint is mocked at the HTTP layer; no network and
no real keys. The same ``list_available_models`` backs the CLI
(``--list-models``) and the WebUI (``POST /api/llm-configs/models``).
"""

import io
import json

import pytest

from refchecker.config.settings import (
    CURATED_FALLBACK_MODELS,
    DEFAULT_EXTRACTION_MODELS,
    DEFAULT_HALLUCINATION_MODELS,
    DEFAULT_WEB_SEARCH_MODELS,
)
from refchecker.llm import model_catalog
from refchecker.llm.model_catalog import list_available_models


class _Response:
    def __init__(self, status_code=200, payload=None, text=""):
        self.status_code = status_code
        self._payload = payload
        self.text = text

    def json(self):
        if self._payload is None:
            raise ValueError("no json")
        return self._payload


@pytest.fixture(autouse=True)
def _isolated(monkeypatch):
    model_catalog.clear_model_cache()
    for var in (
        "OPENAI_API_KEY", "REFCHECKER_OPENAI_API_KEY", "OPENAI_CHAT_KEY", "OPENAI_CHAT_ENDPOINT",
        "ANTHROPIC_API_KEY", "REFCHECKER_ANTHROPIC_API_KEY",
        "GOOGLE_API_KEY", "REFCHECKER_GOOGLE_API_KEY",
        "AZURE_OPENAI_API_KEY", "REFCHECKER_AZURE_API_KEY",
        "AZURE_OPENAI_ENDPOINT", "REFCHECKER_AZURE_ENDPOINT",
    ):
        monkeypatch.delenv(var, raising=False)
    yield
    model_catalog.clear_model_cache()


@pytest.fixture
def http(monkeypatch):
    """Route ``requests.get`` to a handler and record every call."""
    import requests

    calls = []
    state = {"handler": lambda url, headers, params: _Response(200, {"data": []})}

    def fake_get(url, headers=None, params=None, timeout=None):
        calls.append({"url": url, "headers": headers or {}, "params": params, "timeout": timeout})
        return state["handler"](url, headers or {}, params)

    monkeypatch.setattr(requests, "get", fake_get)
    state["calls"] = calls
    return state


def _ids(result):
    return [m["id"] for m in result["models"]]


# ── OpenAI ────────────────────────────────────────────────────────────

def test_openai_lists_live_models_newest_first_and_drops_non_chat(http):
    http["handler"] = lambda url, headers, params: _Response(200, {"object": "list", "data": [
        {"id": "gpt-4.1", "object": "model", "created": 1744000000, "owned_by": "openai"},
        {"id": "gpt-7-nova", "object": "model", "created": 1796000000, "owned_by": "openai"},
        {"id": "text-embedding-3-large", "object": "model", "created": 1790000000},
        {"id": "gpt-image-2.6-flare", "object": "model", "created": 1791000000},
        {"id": "tts-1", "object": "model", "created": 1700000000},
        {"id": "omni-moderation-latest", "object": "model", "created": 1730000000},
        {"id": "gpt-realtime-2.1", "object": "model", "created": 1792000000},
        {"id": "brand-new-family-1", "object": "model", "created": 1795000000},
    ]})

    result = list_available_models("openai", api_key="sk-test")

    assert result["source"] == "live" and result["is_fallback"] is False
    # Unknown new families stay; embeddings/image/tts/moderation/realtime go.
    assert _ids(result) == ["gpt-7-nova", "brand-new-family-1", "gpt-4.1"]
    assert result["models"][0]["created"] == "2026-11-30"
    call = http["calls"][0]
    assert call["url"] == "https://api.openai.com/v1/models"
    assert call["headers"]["Authorization"] == "Bearer sk-test"
    assert "sk-test" not in json.dumps(result)


def test_openai_custom_endpoint_and_env_key(http, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-env")
    http["handler"] = lambda *a: _Response(200, {"data": [{"id": "some-model"}]})

    result = list_available_models("openai", endpoint="https://gateway.example/v1/chat/completions")

    assert _ids(result) == ["some-model"]
    assert http["calls"][0]["url"] == "https://gateway.example/v1/models"
    assert http["calls"][0]["headers"]["Authorization"] == "Bearer sk-env"


def test_missing_key_returns_flagged_fallback_without_http(http):
    result = list_available_models("openai")

    assert result["source"] == "fallback" and result["is_fallback"] is True
    assert _ids(result) == CURATED_FALLBACK_MODELS["openai"]
    assert "No OpenAI API key" in result["error"]
    assert http["calls"] == []


def test_http_error_falls_back_and_redacts_key(http):
    http["handler"] = lambda *a: _Response(
        401, {"error": {"message": "Incorrect API key provided: sk-secret-123"}})

    result = list_available_models("openai", api_key="sk-secret-123")

    assert result["is_fallback"] is True
    assert "401" in result["error"]
    assert "sk-secret-123" not in result["error"]
    assert _ids(result) == CURATED_FALLBACK_MODELS["openai"]


def test_network_exception_falls_back(monkeypatch):
    import requests

    def boom(*a, **kw):
        raise requests.ConnectionError("dns failure")

    monkeypatch.setattr(requests, "get", boom)
    result = list_available_models("google", api_key="g-key")

    assert result["is_fallback"] is True
    assert "dns failure" in result["error"]
    assert _ids(result) == CURATED_FALLBACK_MODELS["google"]


# ── Anthropic (official SDK over a mocked transport) ──────────────────

def test_anthropic_lists_models_through_sdk(monkeypatch):
    anthropic = pytest.importorskip("anthropic")
    try:
        import httpx2 as httpx_impl
    except ImportError:  # anthropic < 1.0 is built on httpx
        import httpx as httpx_impl

    seen = {}

    def handler(request):
        seen["url"] = str(request.url)
        # SDK 2.x sends the key as a bearer token, earlier ones as x-api-key.
        seen["api_key"] = request.headers.get("x-api-key") or request.headers.get("authorization")
        return httpx_impl.Response(200, json={
            "data": [
                {"type": "model", "id": "claude-haiku-4-5-20251001", "display_name": "Claude Haiku 4.5",
                 "created_at": "2025-10-15T00:00:00Z", "max_input_tokens": 200000, "max_tokens": 64000},
                {"type": "model", "id": "claude-nova-6", "display_name": "Claude Nova 6",
                 "created_at": "2026-11-20T00:00:00Z", "max_input_tokens": 1000000, "max_tokens": 128000},
            ],
            "has_more": False, "first_id": "claude-haiku-4-5-20251001", "last_id": "claude-nova-6",
        })

    def fake_client(api_key):
        return anthropic.Anthropic(
            api_key=api_key,
            max_retries=0,
            http_client=anthropic.DefaultHttpxClient(transport=httpx_impl.MockTransport(handler)),
        )

    monkeypatch.setattr(model_catalog, "_anthropic_client", fake_client)
    result = list_available_models("anthropic", api_key="sk-ant-test")

    assert result["source"] == "live", result["error"]
    assert _ids(result) == ["claude-nova-6", "claude-haiku-4-5-20251001"]
    newest = result["models"][0]
    assert newest["display_name"] == "Claude Nova 6"
    assert newest["created"] == "2026-11-20"
    assert newest["context_window"] == 1000000
    assert "/v1/models" in seen["url"]
    assert "sk-ant-test" in seen["api_key"]


def test_anthropic_sdk_error_falls_back(monkeypatch):
    def broken(api_key):
        raise RuntimeError("401 authentication_error")

    monkeypatch.setattr(model_catalog, "_anthropic_client", broken)
    result = list_available_models("anthropic", api_key="bad")

    assert result["is_fallback"] is True
    assert _ids(result) == CURATED_FALLBACK_MODELS["anthropic"]


# ── Google Gemini ─────────────────────────────────────────────────────

def test_google_pages_filters_by_generate_content_and_sends_key_in_header(http):
    pages = {
        None: {"models": [
            {"name": "models/gemini-3.1-flash-lite", "displayName": "Gemini 3.1 Flash-Lite",
             "inputTokenLimit": 1048576, "supportedGenerationMethods": ["generateContent", "countTokens"]},
            {"name": "models/gemini-embedding-001", "displayName": "Gemini Embedding",
             "supportedGenerationMethods": ["embedContent"]},
        ], "nextPageToken": "p2"},
        "p2": {"models": [
            {"name": "models/gemini-5-quartz", "displayName": "Gemini 5 Quartz",
             "inputTokenLimit": 2000000, "supportedGenerationMethods": ["generateContent"]},
            {"name": "models/gemini-4-live", "supportedGenerationMethods": ["generateContent"]},
            {"name": "models/gemini-3.8-flash-tts", "supportedGenerationMethods": ["generateContent"]},
        ]},
    }
    http["handler"] = lambda url, headers, params: _Response(200, pages[(params or {}).get("pageToken")])

    result = list_available_models("gemini", api_key="g-key")

    assert result["provider"] == "google" and result["source"] == "live"
    # No created date from Google: ordered by the version numbers in the id.
    assert _ids(result) == ["gemini-5-quartz", "gemini-3.1-flash-lite"]
    assert result["models"][0]["context_window"] == 2000000
    assert result["models"][1]["display_name"] == "Gemini 3.1 Flash-Lite"
    assert len(http["calls"]) == 2
    first = http["calls"][0]
    assert first["url"] == "https://generativelanguage.googleapis.com/v1beta/models"
    assert first["headers"]["x-goog-api-key"] == "g-key"
    assert "key" not in (first["params"] or {})


# ── Azure OpenAI ──────────────────────────────────────────────────────

def test_azure_uses_v1_models_route_with_api_key_header(http):
    http["handler"] = lambda *a: _Response(200, {"object": "list", "data": [
        {"id": "gpt-6-luna", "object": "model", "created": 1790000000, "owned_by": "system"},
    ]})

    result = list_available_models(
        "azure", api_key="az-key", endpoint="https://res.openai.azure.com/")

    assert _ids(result) == ["gpt-6-luna"]
    assert "deployment name" in result["note"]
    call = http["calls"][0]
    assert call["url"] == "https://res.openai.azure.com/openai/v1/models"
    assert call["headers"] == {"api-key": "az-key"}


def test_azure_without_endpoint_falls_back(http):
    result = list_available_models("azure", api_key="az-key")
    assert result["is_fallback"] is True and http["calls"] == []


# ── OpenAI-compatible servers (vLLM / Ollama / LiteLLM proxy) ─────────

@pytest.mark.parametrize("endpoint, expected_url", [
    ("http://localhost:8000", "http://localhost:8000/v1/models"),
    ("http://localhost:8000/v1", "http://localhost:8000/v1/models"),
    ("http://localhost:11434/v1/", "http://localhost:11434/v1/models"),
    ("http://localhost:8000/v1/chat/completions", "http://localhost:8000/v1/models"),
])
def test_vllm_style_endpoint_url_and_no_filtering(http, endpoint, expected_url):
    http["handler"] = lambda *a: _Response(200, {"data": [
        {"id": "meta-llama/Llama-3.3-70B-Instruct", "created": 1765000000, "max_model_len": 131072},
        {"id": "my-org/audio-llm"},
    ]})

    result = list_available_models("vllm", endpoint=endpoint)

    assert http["calls"][0]["url"] == expected_url
    assert http["calls"][0]["headers"] == {}
    # A self-hosted server lists only what the user deployed: nothing is hidden.
    assert set(_ids(result)) == {"meta-llama/Llama-3.3-70B-Instruct", "my-org/audio-llm"}
    assert result["models"][0]["context_window"] == 131072


def test_litellm_proxy_endpoint_is_queried_like_openai(http):
    http["handler"] = lambda *a: _Response(200, {"data": [{"id": "bedrock-claude"}, {"id": "team-gpt"}]})

    result = list_available_models("litellm", api_key="sk-proxy", endpoint="http://proxy:4000")

    assert http["calls"][0]["url"] == "http://proxy:4000/v1/models"
    assert http["calls"][0]["headers"]["Authorization"] == "Bearer sk-proxy"
    assert set(_ids(result)) == {"bedrock-claude", "team-gpt"}


def test_litellm_sdk_uses_get_valid_models(monkeypatch):
    import sys
    import types

    fake = types.ModuleType("litellm")
    seen = {}

    def get_valid_models(check_provider_endpoint=False):
        seen["check_provider_endpoint"] = check_provider_endpoint
        return ["anthropic/claude-nova-6", "openai/text-embedding-3-small", "openai/gpt-7-nova"]

    fake.get_valid_models = get_valid_models
    monkeypatch.setitem(sys.modules, "litellm", fake)

    result = list_available_models("litellm")

    assert seen["check_provider_endpoint"] is True
    assert result["source"] == "live"
    assert set(_ids(result)) == {"anthropic/claude-nova-6", "openai/gpt-7-nova"}


def test_chatgpt_uses_account_catalog(monkeypatch):
    from refchecker.llm import chatgpt_auth

    monkeypatch.setattr(chatgpt_auth, "list_models", lambda owner: [
        {"slug": "gpt-6.1-sol", "display_name": "GPT-6.1 Sol"},
    ])
    result = list_available_models("chatgpt", credential_owner="local")

    assert result["source"] == "live"
    assert result["models"][0] == {
        "id": "gpt-6.1-sol", "display_name": "GPT-6.1 Sol", "created": None, "context_window": None,
    }


# ── Cache ─────────────────────────────────────────────────────────────

def test_live_results_are_cached_briefly_and_refresh_bypasses(http):
    http["handler"] = lambda *a: _Response(200, {"data": [{"id": "gpt-7-nova", "created": 1796000000}]})

    first = list_available_models("openai", api_key="sk-a")
    second = list_available_models("openai", api_key="sk-a")
    other_key = list_available_models("openai", api_key="sk-b")
    refreshed = list_available_models("openai", api_key="sk-a", refresh=True)

    assert first["cached"] is False and second["cached"] is True
    assert other_key["cached"] is False and refreshed["cached"] is False
    assert len(http["calls"]) == 3


def test_fallback_results_are_not_cached(http):
    http["handler"] = lambda *a: _Response(500, None, "boom")
    assert list_available_models("openai", api_key="sk-a")["is_fallback"] is True
    http["handler"] = lambda *a: _Response(200, {"data": [{"id": "gpt-7-nova"}]})
    assert list_available_models("openai", api_key="sk-a")["source"] == "live"


def test_cache_expires(http, monkeypatch):
    http["handler"] = lambda *a: _Response(200, {"data": [{"id": "gpt-7-nova"}]})
    list_available_models("openai", api_key="sk-a")
    monkeypatch.setattr(model_catalog, "CACHE_TTL_SECONDS", 0.0)
    assert list_available_models("openai", api_key="sk-a")["cached"] is False


# ── Curated defaults ──────────────────────────────────────────────────

def test_unknown_provider_is_reported_not_raised():
    result = list_available_models("nope")
    assert result["is_fallback"] is True and result["models"] == []
    assert "Unknown" in result["error"]


@pytest.mark.parametrize("provider", ["openai", "anthropic", "google"])
def test_defaults_are_in_the_curated_list_and_not_retired_ids(provider):
    retired = {
        "gemini-3.1-flash-lite-preview", "gemini-2.0-flash", "gemini-1.5-pro", "gemini-1.5-flash",
        "gpt-4-turbo", "o1", "o1-mini", "o3-mini",
        "claude-3-7-sonnet-latest", "claude-3-5-sonnet-latest", "claude-3-5-haiku-latest",
    }
    curated = CURATED_FALLBACK_MODELS[provider]
    assert not retired & set(curated)
    for table in (DEFAULT_EXTRACTION_MODELS, DEFAULT_HALLUCINATION_MODELS, DEFAULT_WEB_SEARCH_MODELS):
        assert table[provider] in curated


# ── CLI rendering ─────────────────────────────────────────────────────

def test_print_model_lists_labels_live_and_fallback(http):
    http["handler"] = lambda *a: _Response(200, {"data": [{"id": "gpt-7-nova", "created": 1796000000}]})
    out = io.StringIO()
    assert model_catalog.print_model_lists("openai", api_key="sk-a", out=out) == 0
    text = out.getvalue()
    assert "openai: live list (1 models)" in text
    assert "gpt-7-nova" in text and "2026-11-30" in text

    out = io.StringIO()
    model_catalog.print_model_lists("anthropic", out=out)
    assert "FALLBACK" in out.getvalue()
    assert "No Anthropic API key" in out.getvalue()


def test_print_model_lists_json(http):
    http["handler"] = lambda *a: _Response(200, {"data": [{"id": "gpt-7-nova"}]})
    out = io.StringIO()
    model_catalog.print_model_lists("openai", api_key="sk-a", as_json=True, out=out)
    payload = json.loads(out.getvalue())
    assert payload["source"] == "live" and payload["models"][0]["id"] == "gpt-7-nova"
    assert "sk-a" not in out.getvalue()


def test_providers_to_list_defaults(monkeypatch):
    assert model_catalog.providers_to_list("", "google") == ["google"]
    assert model_catalog.providers_to_list("gemini") == ["google"]
    assert model_catalog.providers_to_list("") == ["openai", "anthropic", "google"]
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
    assert model_catalog.providers_to_list("") == ["anthropic"]
    assert "chatgpt" not in model_catalog.providers_to_list("all")


# ── CLI entry points (both call the same core function) ───────────────

def test_academic_refchecker_list_models_flag(http, monkeypatch, capsys):
    import sys

    from refchecker.core import refchecker as core

    monkeypatch.setenv("OPENAI_API_KEY", "sk-env")
    http["handler"] = lambda *a: _Response(200, {"data": [{"id": "gpt-7-nova", "created": 1796000000}]})
    monkeypatch.setattr(sys, "argv", ["academic-refchecker", "--list-models", "openai"])

    assert core.main() == 0
    out = capsys.readouterr().out
    assert "openai: live list (1 models)" in out and "gpt-7-nova" in out
    # Same key resolution as a check: the provider's environment variable.
    assert http["calls"][0]["headers"]["Authorization"] == "Bearer sk-env"


def test_academic_refchecker_list_models_defaults_to_llm_provider(http, monkeypatch, capsys):
    import sys

    from refchecker.core import refchecker as core

    monkeypatch.setattr(sys, "argv", [
        "academic-refchecker", "--llm-provider", "vllm", "--llm-endpoint", "http://localhost:8000",
        "--list-models", "--report-format", "json",
    ])
    http["handler"] = lambda *a: _Response(200, {"data": [{"id": "local/model"}]})

    assert core.main() == 0
    out = capsys.readouterr().out
    payload = json.loads(out[out.index("{"):])
    assert payload["provider"] == "vllm" and payload["models"][0]["id"] == "local/model"
    assert http["calls"][0]["url"] == "http://localhost:8000/v1/models"


def test_webui_cli_list_models_flag(http, capsys):
    from backend import cli

    args = cli.build_check_parser().parse_args(
        ["--list-models", "openai", "--llm-api-key", "sk-flag", "--json"])
    http["handler"] = lambda *a: _Response(200, {"data": [{"id": "gpt-7-nova"}]})

    assert cli.run_check(args) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["source"] == "live"
    assert http["calls"][0]["headers"]["Authorization"] == "Bearer sk-flag"


def test_cli_accepts_arbitrary_model_ids():
    from backend import cli

    args = cli.build_check_parser().parse_args([
        "--paper", "x.pdf", "--llm-model", "totally-new-model-2027",
        "--hallucination-model", "another-unreleased-model",
    ])
    assert args.llm_model == "totally-new-model-2027"
    assert args.hallucination_model == "another-unreleased-model"
