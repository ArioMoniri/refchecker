"""Live model discovery shared by the CLI, bulk runner and WebUI.

``list_available_models`` asks the provider which models the configured key
can use, so newly released models show up without a code change. A small
curated list (``CURATED_FALLBACK_MODELS``) is returned only when the live call
fails, and the result says so. Nothing here validates a model id: any id the
user types is passed to the provider as-is.

Endpoints used (checked against provider docs, December 2026):

* OpenAI / OpenAI-compatible (vLLM, Ollama, LiteLLM proxy): ``GET {base}/models``
  -> ``{"data": [{"id", "created", "owned_by"}]}``
* Anthropic: ``client.models.list()`` (``GET /v1/models``) ->
  ``id``, ``display_name``, ``created_at``, ``max_input_tokens``
* Google Gemini: ``GET /v1beta/models`` (paged) -> ``name``, ``displayName``,
  ``inputTokenLimit``, ``supportedGenerationMethods``
* Azure OpenAI: ``GET {endpoint}/openai/v1/models`` (OpenAI shape)
* LiteLLM SDK: ``litellm.get_valid_models(check_provider_endpoint=True)``
"""

from __future__ import annotations

import hashlib
import logging
import re
import threading
import time
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional

from refchecker.config.settings import (
    CURATED_FALLBACK_MODELS,
    DEFAULT_EXTRACTION_MODELS,
    LLM_PROVIDERS,
    resolve_api_key,
    resolve_endpoint,
    shared_server,
)

logger = logging.getLogger(__name__)

OPENAI_BASE_URL = "https://api.openai.com/v1"
GOOGLE_MODELS_URL = "https://generativelanguage.googleapis.com/v1beta/models"
REQUEST_TIMEOUT = 10.0
CACHE_TTL_SECONDS = 300.0

AZURE_DEPLOYMENT_NOTE = (
    "Azure lists the models available to the resource; enter your deployment name."
)

# Id tokens that mark a model as not usable for chat/text generation. Matching
# is on whole tokens so an unknown new family is never hidden by accident.
_NON_CHAT_TOKENS = frozenset({
    "embedding", "embeddings", "embed", "tts", "whisper", "transcribe",
    "transcription", "moderation", "dall", "image", "images", "imagen",
    "realtime", "audio", "speech", "rerank", "reranker", "veo", "sora",
    "lyria", "aqa", "live", "babbage", "davinci",
})

_cache: Dict[tuple, Dict[str, Any]] = {}
_cache_lock = threading.Lock()


def normalize_provider(provider: Optional[str]) -> str:
    name = (provider or "").strip().lower()
    return "google" if name == "gemini" else name


def is_chat_model(model_id: str) -> bool:
    """False for ids that are clearly embedding/audio/image/moderation models."""
    tokens = set(re.split(r"[^a-z0-9]+", (model_id or "").lower()))
    return not (tokens & _NON_CHAT_TOKENS)


def _version_key(model_id: str) -> tuple:
    return tuple(int(n) for n in re.findall(r"\d+", model_id or ""))


def sort_newest_first(models: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Dated entries first (newest date first), then by version numbers in the id."""
    dated = [m for m in models if m.get("created")]
    undated = [m for m in models if not m.get("created")]
    dated.sort(key=lambda m: (m["created"], _version_key(m["id"]), m["id"]), reverse=True)
    undated.sort(key=lambda m: (_version_key(m["id"]), m["id"]), reverse=True)
    return dated + undated


def _iso_date(value: Any) -> Optional[str]:
    """Normalize a unix timestamp / datetime / ISO string to ``YYYY-MM-DD``."""
    if value in (None, "", 0):
        return None
    try:
        if isinstance(value, datetime):
            return value.date().isoformat()
        if isinstance(value, (int, float)):
            return datetime.fromtimestamp(float(value), tz=timezone.utc).date().isoformat()
        text = str(value)
        return datetime.fromisoformat(text.replace("Z", "+00:00")).date().isoformat()
    except (ValueError, OverflowError, OSError):
        return None


def _entry(model_id: str, display_name: Optional[str] = None, created: Any = None,
           context_window: Any = None) -> Dict[str, Any]:
    try:
        window = int(context_window) if context_window else None
    except (TypeError, ValueError):
        window = None
    return {
        "id": model_id,
        "display_name": display_name or model_id,
        "created": _iso_date(created),
        "context_window": window,
    }


def _finalize(entries: List[Dict[str, Any]], *, filter_chat: bool = True) -> List[Dict[str, Any]]:
    seen: set = set()
    unique = []
    for entry in entries:
        model_id = entry.get("id")
        if not model_id or model_id in seen:
            continue
        if filter_chat and not is_chat_model(model_id):
            continue
        seen.add(model_id)
        unique.append(entry)
    return sort_newest_first(unique)


def fallback_models(provider: str) -> List[Dict[str, Any]]:
    """Curated offline list for *provider* (already newest first)."""
    return [_entry(model_id) for model_id in CURATED_FALLBACK_MODELS.get(provider, [])]


# ── Provider fetchers ─────────────────────────────────────────────────

def _http_get_json(url: str, *, headers: Optional[Dict[str, str]] = None,
                   params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    import requests

    # A checked endpoint may not point elsewhere (see ``refchecker.llm.clients``).
    options = {"allow_redirects": False} if shared_server() else {}
    response = requests.get(url, headers=headers or {}, params=params, timeout=REQUEST_TIMEOUT, **options)
    if response.status_code != 200:
        detail = ""
        try:
            body = response.json()
            error = body.get("error") if isinstance(body, dict) else None
            detail = (error.get("message") if isinstance(error, dict) else error) or ""
        except ValueError:
            detail = (response.text or "")[:200]
        raise RuntimeError(f"HTTP {response.status_code} from model list endpoint: {detail}".strip())
    return response.json()


def _strip_endpoint(endpoint: str) -> str:
    base = endpoint.strip().rstrip("/")
    for suffix in ("/chat/completions", "/completions", "/models"):
        if base.endswith(suffix):
            base = base[: -len(suffix)]
    return base.rstrip("/")


def _openai_shape(payload: Dict[str, Any]) -> List[Dict[str, Any]]:
    data = payload.get("data") if isinstance(payload, dict) else payload
    entries = []
    for item in data or []:
        if isinstance(item, dict) and item.get("id"):
            entries.append(_entry(
                item["id"],
                created=item.get("created"),
                # Not part of the OpenAI schema; vLLM and some gateways add it.
                context_window=item.get("max_model_len") or item.get("context_window")
                or item.get("context_length"),
            ))
    return entries


def _fetch_openai(api_key: Optional[str], endpoint: Optional[str]) -> List[Dict[str, Any]]:
    if not api_key:
        raise RuntimeError("No OpenAI API key configured")
    base = _strip_endpoint(endpoint) if endpoint else OPENAI_BASE_URL
    payload = _http_get_json(f"{base}/models", headers={"Authorization": f"Bearer {api_key}"})
    return _openai_shape(payload)


def _fetch_openai_compatible(api_key: Optional[str], endpoint: Optional[str]) -> List[Dict[str, Any]]:
    """vLLM / Ollama / LiteLLM-proxy style servers exposing ``/v1/models``."""
    if not endpoint:
        raise RuntimeError("No endpoint configured")
    base = _strip_endpoint(endpoint)
    url = f"{base}/models" if re.search(r"/v\d+$", base) else f"{base}/v1/models"
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    return _openai_shape(_http_get_json(url, headers=headers))


def _anthropic_client(api_key: str):
    import anthropic

    return anthropic.Anthropic(api_key=api_key, timeout=REQUEST_TIMEOUT, max_retries=0)


def _fetch_anthropic(api_key: Optional[str], endpoint: Optional[str]) -> List[Dict[str, Any]]:
    if not api_key:
        raise RuntimeError("No Anthropic API key configured")
    client = _anthropic_client(api_key)
    entries = []
    # Iterating the page object follows pagination.
    for model in client.models.list(limit=1000):
        entries.append(_entry(
            model.id,
            display_name=getattr(model, "display_name", None),
            created=getattr(model, "created_at", None),
            context_window=getattr(model, "max_input_tokens", None),
        ))
    return entries


def _fetch_google(api_key: Optional[str], endpoint: Optional[str]) -> List[Dict[str, Any]]:
    if not api_key:
        raise RuntimeError("No Google API key configured")
    entries = []
    page_token = None
    for _ in range(20):
        params: Dict[str, Any] = {"pageSize": 1000}
        if page_token:
            params["pageToken"] = page_token
        payload = _http_get_json(GOOGLE_MODELS_URL, headers={"x-goog-api-key": api_key}, params=params)
        for item in payload.get("models", []):
            methods = item.get("supportedGenerationMethods")
            if methods is not None and "generateContent" not in methods:
                continue
            name = (item.get("name") or "").split("/", 1)[-1]
            if name:
                entries.append(_entry(
                    name,
                    display_name=item.get("displayName"),
                    context_window=item.get("inputTokenLimit"),
                ))
        page_token = payload.get("nextPageToken")
        if not page_token:
            break
    return entries


def _fetch_azure(api_key: Optional[str], endpoint: Optional[str]) -> List[Dict[str, Any]]:
    if not api_key or not endpoint:
        raise RuntimeError("Azure OpenAI needs both an API key and an endpoint")
    base = _strip_endpoint(endpoint)
    base = re.sub(r"/openai(/v1)?$", "", base)
    payload = _http_get_json(f"{base}/openai/v1/models", headers={"api-key": api_key})
    return _openai_shape(payload)


def _fetch_litellm(api_key: Optional[str], endpoint: Optional[str]) -> List[Dict[str, Any]]:
    if endpoint:
        return _fetch_openai_compatible(api_key, endpoint)
    from refchecker.llm.providers import import_litellm

    litellm = import_litellm()
    try:
        ids = litellm.get_valid_models(check_provider_endpoint=True)
    except TypeError:
        ids = litellm.get_valid_models()
    if not ids:
        raise RuntimeError("LiteLLM found no provider credentials in the environment")
    return [_entry(model_id) for model_id in ids]


def _fetch_chatgpt(owner: str) -> List[Dict[str, Any]]:
    from refchecker.llm.chatgpt_auth import list_models

    return [_entry(item["slug"], display_name=item.get("display_name")) for item in list_models(owner)]


_FETCHERS: Dict[str, Callable[[Optional[str], Optional[str]], List[Dict[str, Any]]]] = {
    "openai": _fetch_openai,
    "anthropic": _fetch_anthropic,
    "google": _fetch_google,
    "azure": _fetch_azure,
    "vllm": _fetch_openai_compatible,
    "litellm": _fetch_litellm,
}


# ── Public API ────────────────────────────────────────────────────────

def _cache_key(provider: str, api_key: Optional[str], endpoint: Optional[str], owner: str) -> tuple:
    digest = hashlib.sha256((api_key or "").encode("utf-8")).hexdigest()[:16]
    return (provider, endpoint or "", digest, owner)


def clear_model_cache() -> None:
    with _cache_lock:
        _cache.clear()


def _sanitize_error(error: Exception, api_key: Optional[str]) -> str:
    message = str(error) or error.__class__.__name__
    if api_key:
        message = message.replace(api_key, "[REDACTED]")
    message = re.sub(r"(key=)[^&\s]+", r"\1[REDACTED]", message)
    return message[:300]


def list_available_models(
    provider: str,
    api_key: Optional[str] = None,
    endpoint: Optional[str] = None,
    *,
    refresh: bool = False,
    resolve_env: bool = True,
    credential_owner: str = "local",
) -> Dict[str, Any]:
    """Return the models *provider* serves for the given (or configured) key.

    The key and endpoint are resolved exactly like a check does: explicit
    arguments first, then the provider's environment variables (skipped with
    ``resolve_env=False``).

    Result: ``{"provider", "source": "live"|"fallback", "is_fallback",
    "models": [{"id", "display_name", "created", "context_window"}],
    "error", "note", "default_model", "cached", "fetched_at"}``. ``models`` is
    newest first. ``source == "fallback"`` means the live lookup failed and
    ``models`` is the curated offline list; ``error`` says why. API keys are
    never included in the result.
    """
    provider = normalize_provider(provider)
    api_key = (api_key or "").strip() or None
    endpoint = (endpoint or "").strip() or None
    if resolve_env and provider != "chatgpt":
        api_key = resolve_api_key(provider, api_key)
        endpoint = resolve_endpoint(provider, endpoint)

    result: Dict[str, Any] = {
        "provider": provider,
        "source": "fallback",
        "is_fallback": True,
        "models": [],
        "error": None,
        "note": AZURE_DEPLOYMENT_NOTE if provider == "azure" else None,
        "default_model": DEFAULT_EXTRACTION_MODELS.get(provider),
        "cached": False,
        "fetched_at": time.time(),
    }
    if provider not in LLM_PROVIDERS:
        result["error"] = f"Unknown LLM provider: {provider}"
        return result

    key = _cache_key(provider, api_key, endpoint, credential_owner)
    if not refresh:
        with _cache_lock:
            cached = _cache.get(key)
        if cached and time.time() - cached["fetched_at"] < CACHE_TTL_SECONDS:
            return {**cached, "models": [dict(m) for m in cached["models"]], "cached": True}

    try:
        if provider == "chatgpt":
            entries = _fetch_chatgpt(credential_owner)
            models = _finalize(entries, filter_chat=False)
        else:
            entries = _FETCHERS[provider](api_key, endpoint)
            # A self-hosted server only lists what the user deployed on it.
            models = _finalize(entries, filter_chat=provider != "vllm")
        if not models:
            raise RuntimeError("The provider returned no usable models")
        result.update(source="live", is_fallback=False, models=models)
        with _cache_lock:
            _cache[key] = {**result, "models": [dict(m) for m in models]}
    except Exception as exc:  # noqa: BLE001 - any failure degrades to the curated list
        result["error"] = _sanitize_error(exc, api_key)
        result["models"] = fallback_models(provider)
        logger.debug("Live model lookup failed for %s: %s", provider, result["error"])
    return result


def format_model_table(result: Dict[str, Any]) -> str:
    """Plain-text rendering used by ``--list-models``."""
    provider = result.get("provider", "")
    if result.get("is_fallback"):
        header = f"{provider}: FALLBACK list (live lookup failed: {result.get('error') or 'unknown error'})"
    else:
        header = f"{provider}: live list ({len(result.get('models', []))} models)"
    lines = [header]
    if result.get("note"):
        lines.append(f"  note: {result['note']}")
    default_model = result.get("default_model")
    for model in result.get("models", []):
        parts = [f"  {model['id']}"]
        if model.get("display_name") and model["display_name"] != model["id"]:
            parts.append(f"({model['display_name']})")
        if model.get("created"):
            parts.append(model["created"])
        if model.get("context_window"):
            parts.append(f"{model['context_window']:,} ctx")
        if model["id"] == default_model:
            parts.append("[default]")
        lines.append("  ".join(parts))
    return "\n".join(lines)


# ── CLI helper (shared by ``academic-refchecker`` and ``refchecker-webui check``) ──

def providers_to_list(requested: Optional[str], default_provider: Optional[str] = None) -> List[str]:
    """Providers ``--list-models [PROVIDER]`` should query."""
    requested = normalize_provider(requested)
    if requested == "all":
        return [p for p in LLM_PROVIDERS if p != "chatgpt"]
    if requested:
        return [requested]
    if default_provider:
        return [normalize_provider(default_provider)]
    configured = [
        p for p in ("openai", "anthropic", "google", "azure")
        if resolve_api_key(p)
    ]
    return configured or ["openai", "anthropic", "google"]


def print_model_lists(
    requested: Optional[str],
    *,
    default_provider: Optional[str] = None,
    api_key: Optional[str] = None,
    endpoint: Optional[str] = None,
    as_json: bool = False,
    out=None,
) -> int:
    """Print live model lists for the requested provider(s); returns an exit code."""
    import json
    import sys

    out = out or sys.stdout
    providers = providers_to_list(requested, default_provider)
    single = len(providers) == 1
    results = [
        list_available_models(
            provider,
            api_key if single else None,
            endpoint if single else None,
            refresh=True,
        )
        for provider in providers
    ]
    if as_json:
        print(json.dumps(results if not single else results[0], indent=2), file=out)
    else:
        print("\n\n".join(format_model_table(result) for result in results), file=out)
        print("\nAny model id can be passed to --llm-model / --hallucination-model, "
              "including ones not listed here.", file=out)
    return 0
