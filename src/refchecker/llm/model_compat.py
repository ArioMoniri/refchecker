"""Request-parameter compatibility for model ids the code has never seen.

New models keep dropping or renaming optional request parameters
(``temperature``/``top_p`` rejected, ``max_tokens`` renamed to
``max_completion_tokens``, ...). Instead of an allowlist of model names, every
provider call goes through ``call_with_param_fallback``: when the provider
answers 400 and names one of the optional parameters we sent, the call is
retried once without it (or with it renamed) and the outcome is remembered for
that provider/model for the rest of the process.
"""

from __future__ import annotations

import logging
import re
import threading
from typing import Any, Callable, Dict, Optional, Tuple

logger = logging.getLogger(__name__)

# Parameters that may be dropped without changing what the request asks for.
DROPPABLE_PARAMS = (
    "temperature", "top_p", "top_k", "presence_penalty", "frequency_penalty",
    "seed", "stop", "logprobs", "max_output_tokens",
)
# Output-limit spellings that replace each other.
RENAMES = {
    "max_tokens": "max_completion_tokens",
    "max_completion_tokens": "max_tokens",
}
_MAX_ADJUSTMENTS = 4
_RANGE_ERROR = re.compile(r"too large|too small|at most|at least|less than|greater than|exceed")

# Reasoning models spend output tokens on hidden reasoning before any visible
# text, so the small caps used for short answers return empty responses.
OPENAI_REASONING_MIN_OUTPUT_TOKENS = 25000
ANTHROPIC_THINKING_MIN_OUTPUT_TOKENS = 16000
# Gemini counts its thinking in max_output_tokens as well.
GOOGLE_THINKING_MIN_OUTPUT_TOKENS = 16000

# Why a model stopped, in one spelling for every provider.
STOP = "stop"
LENGTH = "length"
REFUSAL = "refusal"
FILTERED = "filtered"
UNKNOWN = "unknown"

_FINISH = {
    "stop": STOP, "end_turn": STOP, "stop_sequence": STOP, "completed": STOP,
    "length": LENGTH, "max_tokens": LENGTH, "model_context_window_exceeded": LENGTH, "max_output_tokens": LENGTH,
    "refusal": REFUSAL, "content_filter": FILTERED, "safety": FILTERED, "recitation": FILTERED,
    "prohibited_content": FILTERED, "blocklist": FILTERED, "spii": FILTERED,
}

# (provider, model) -> {param: None (drop) | new name}
_learned: Dict[Tuple[str, str], Dict[str, Optional[str]]] = {}
_lock = threading.Lock()


def reset_learned_params() -> None:
    with _lock:
        _learned.clear()


def learned_params(provider: str, model: str) -> Dict[str, Optional[str]]:
    with _lock:
        return dict(_learned.get((provider, model or ""), {}))


def _remember(provider: str, model: str, param: str, replacement: Optional[str]) -> None:
    with _lock:
        _learned.setdefault((provider, model or ""), {})[param] = replacement


def apply_learned_params(provider: str, model: str, params: Dict[str, Any]) -> Dict[str, Any]:
    """Apply earlier drop/rename outcomes for this provider/model to *params*."""
    adjusted = dict(params)
    for param, replacement in learned_params(provider, model).items():
        if param in adjusted:
            value = adjusted.pop(param)
            if replacement and replacement not in adjusted:
                adjusted[replacement] = value
    return adjusted


def _status_code(error: Exception) -> Optional[int]:
    for attr in ("status_code", "code", "http_status"):
        value = getattr(error, attr, None)
        if isinstance(value, int):
            return value
    response = getattr(error, "response", None)
    value = getattr(response, "status_code", None)
    return value if isinstance(value, int) else None


def is_bad_request(error: Exception) -> bool:
    status = _status_code(error)
    if status is not None:
        return status in (400, 422)
    name = error.__class__.__name__.lower()
    text = str(error).lower()
    return "badrequest" in name or "invalid_request" in text or "error code: 400" in text


def rejected_param(error: Exception, params: Dict[str, Any]) -> Optional[str]:
    """Name of the optional parameter in *params* that a 400 error blames."""
    if not is_bad_request(error):
        return None
    text = str(error).lower()
    explicit = getattr(error, "param", None)
    candidates = [p for p in params if p in DROPPABLE_PARAMS or p in RENAMES]
    if _RANGE_ERROR.search(text):
        # "max_tokens is too large" is about the value, not the parameter.
        candidates = [p for p in candidates if p not in RENAMES]
    if isinstance(explicit, str) and explicit in candidates:
        return explicit

    def mentioned(name: str) -> bool:
        return re.search(rf"(?<![a-z_]){re.escape(name)}(?![a-z_])", text) is not None

    # Longest names first: "max_tokens" must not match inside "max_completion_tokens",
    # and an error about max_tokens usually also recommends the other spelling.
    hits = [p for p in sorted(candidates, key=len, reverse=True) if mentioned(p)]
    if not hits:
        # Gemini reports camelCase field names.
        camel = {re.sub(r"_([a-z])", lambda m: m.group(1).upper(), p).lower(): p for p in candidates}
        hits = [p for name, p in camel.items() if name in text]
    return hits[0] if hits else None


def call_with_param_fallback(
    provider: str,
    model: str,
    params: Dict[str, Any],
    call: Callable[[Dict[str, Any]], Any],
) -> Any:
    """Run ``call(params)``, adapting optional *params* the model rejects.

    *params* holds only optional sampling/limit parameters; ``call`` builds the
    full request from whatever subset it receives. Each rejected parameter is
    dropped or renamed once; any other error is raised unchanged.
    """
    current = apply_learned_params(provider, model, params)
    tried: set = set()
    for _ in range(_MAX_ADJUSTMENTS):
        try:
            return call(current)
        except Exception as error:  # noqa: BLE001 - re-raised unless it names a param
            param = rejected_param(error, current)
            if not param or param in tried:
                raise
            tried.add(param)
            replacement = RENAMES.get(param)
            if replacement in tried or replacement in current:
                replacement = None
            value = current.pop(param)
            if replacement:
                current[replacement] = value
            _remember(provider, model, param, replacement)
            logger.info(
                "%s model %s rejected '%s'; retrying %s",
                provider, model, param,
                f"with '{replacement}'" if replacement else "without it",
            )
    return call(current)


# ── First-guess parameter policy ──────────────────────────────────────

_OPENAI_GPT = re.compile(r"(^|[/:._-])gpt-(\d+)")
_OPENAI_O_SERIES = re.compile(r"(^|[/:._-])o\d+(-|$)")


def is_openai_reasoning_model(model: Optional[str]) -> bool:
    """True for OpenAI models that take ``max_completion_tokens`` and no temperature.

    GPT-4.x and older are the closed legacy set; every later ``gpt-N`` and the
    whole o-series are treated as reasoning models, so ids released after this
    code was written get the current parameter set. Names from other vendors
    (served through an OpenAI-compatible endpoint) keep the classic parameters.
    """
    if not model:
        return False
    name = model.lower()
    if _OPENAI_O_SERIES.search(name):
        return True
    match = _OPENAI_GPT.search(name)
    return bool(match) and int(match.group(2)) >= 5


def _claude_version(model: Optional[str]) -> Optional[tuple]:
    match = re.search(r"claude-(?:[a-z]+-)?(\d+)(?:-(\d{1,2}))?(?=[-@\[.:]|$)", (model or "").lower())
    if not match:
        return None
    return (int(match.group(1)), int(match.group(2) or 0))


def anthropic_accepts_temperature(model: Optional[str]) -> bool:
    """True if *model* is a Claude model that still honours ``temperature``.

    Claude 4.6 and earlier accept sampling parameters; Opus 4.7 and later
    reject them, so unparseable (likely newer) names are treated as not
    accepting it. API version ``2026-10-21`` (sent by anthropic SDK 2.x)
    rejects them on every model; that case is handled by
    ``call_with_param_fallback``, which drops the parameter after the first 400.
    """
    version = _claude_version(model)
    return version is not None and version < (4, 7)


def anthropic_thinks_by_default(model: Optional[str]) -> bool:
    """True for Claude models that run adaptive thinking when ``thinking`` is omitted."""
    version = _claude_version(model)
    return version is None or version >= (5, 0)


def finish_reason(value: Any) -> str:
    """STOP, LENGTH, REFUSAL, FILTERED or UNKNOWN for any provider's stop reason."""
    text = str(getattr(value, "value", None) or getattr(value, "name", None) or value or "").lower()
    return _FINISH.get(text.rsplit(".", 1)[-1], UNKNOWN)


def response_finish_reason(response: Any) -> str:
    """Why the model stopped, read from a response of any supported SDK."""
    if getattr(response, "stop_reason", None):                      # Anthropic Messages
        return finish_reason(response.stop_reason)
    choices = getattr(response, "choices", None)
    if choices:                                                     # Chat Completions, LiteLLM
        if getattr(getattr(choices[0], "message", None), "refusal", None):
            return REFUSAL
        return finish_reason(getattr(choices[0], "finish_reason", None))
    if hasattr(response, "candidates"):                             # Gemini
        candidates = response.candidates or []
        return finish_reason(getattr(candidates[0], "finish_reason", None)) if candidates else FILTERED
    details = getattr(response, "incomplete_details", None)         # Responses API
    return finish_reason(getattr(details, "reason", None) or getattr(response, "status", None))


def litellm_token_budget(model: Optional[str], requested: int) -> int:
    """Output cap for a LiteLLM id, by the family named in it."""
    name = (model or "").lower()
    if "claude" in name:
        return output_token_budget("anthropic", model, requested)
    return output_token_budget("google" if "gemini" in name else "openai", model, requested)


def output_token_budget(provider: str, model: Optional[str], requested: int) -> int:
    """Raise small output caps for models whose reasoning counts against them."""
    if provider == "anthropic":
        if anthropic_thinks_by_default(model):
            return max(requested, ANTHROPIC_THINKING_MIN_OUTPUT_TOKENS)
        return requested
    if provider == "google":
        return max(requested, GOOGLE_THINKING_MIN_OUTPUT_TOKENS)
    if is_openai_reasoning_model(model):
        return max(requested, OPENAI_REASONING_MIN_OUTPUT_TOKENS)
    return requested


def openai_chat_params(model: Optional[str], max_tokens: int, temperature: Optional[float]) -> Dict[str, Any]:
    """Optional chat-completions parameters to try first for *model*."""
    if is_openai_reasoning_model(model):
        return {"max_completion_tokens": output_token_budget("openai", model, max_tokens)}
    params: Dict[str, Any] = {"max_tokens": max_tokens}
    if temperature is not None:
        params["temperature"] = temperature
    return params


def anthropic_request_kwargs(params: Dict[str, Any]) -> Dict[str, Any]:
    """Messages-API kwargs for the optional *params* (temperature rides in extra_body)."""
    if "temperature" in params:
        return {"extra_body": {"temperature": params["temperature"]}}
    return {}


def anthropic_optional_params(model: Optional[str], temperature: Optional[float]) -> Dict[str, Any]:
    if temperature is not None and anthropic_accepts_temperature(model):
        return {"temperature": temperature}
    return {}


def anthropic_text(response: Any) -> str:
    """Concatenate the text blocks of a Messages response.

    Models that think by default put ``thinking`` blocks first, so reading
    ``content[0]`` returns no text for them.
    """
    parts = []
    for block in getattr(response, "content", None) or []:
        block_type = block.get("type") if isinstance(block, dict) else getattr(block, "type", "")
        if block_type == "text":
            text = block.get("text") if isinstance(block, dict) else getattr(block, "text", "")
            if text:
                parts.append(text)
    return "".join(parts)
