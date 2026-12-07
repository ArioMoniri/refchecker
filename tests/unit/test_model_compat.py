"""Request tolerance for model ids newer than the code.

A provider that answers 400 and names an optional parameter gets one retry
without it (or with it renamed); the outcome is remembered per provider/model.
Mock clients only: no network, no real keys.
"""

from types import SimpleNamespace

import pytest

from refchecker.llm import model_compat
from refchecker.llm.model_compat import call_with_param_fallback
from refchecker.llm.providers import (
    AnthropicProvider,
    AzureProvider,
    GoogleProvider,
    OpenAIProvider,
    azure_api_version,
    openai_chat_completion,
)


class BadRequest(Exception):
    def __init__(self, message, status_code=400, param=None):
        super().__init__(message)
        self.status_code = status_code
        self.param = param


@pytest.fixture(autouse=True)
def _fresh_memory():
    model_compat.reset_learned_params()
    yield
    model_compat.reset_learned_params()


def _chat_response(text="ok"):
    return SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=text))],
        usage=SimpleNamespace(prompt_tokens=1, completion_tokens=1),
    )


class _ScriptedChat:
    """chat.completions.create that rejects the listed params, in order."""

    def __init__(self, reject):
        self.reject = dict(reject)
        self.calls = []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    def _create(self, **kwargs):
        self.calls.append(kwargs)
        for param, message in self.reject.items():
            if param in kwargs:
                raise BadRequest(message)
        return _chat_response()


# ── First-guess policy ────────────────────────────────────────────────

@pytest.mark.parametrize("model, reasoning", [
    ("gpt-4.1", False), ("gpt-4o-mini", False), ("gpt-3.5-turbo", False), ("gpt-4-turbo", False),
    ("gpt-5", True), ("gpt-5.1-mini", True), ("gpt-6-luna", True), ("gpt-6.2-astra", True),
    ("gpt-7", True), ("o1", True), ("o3-mini", True), ("o4-mini", True), ("o5", True),
    ("azure/o3-mini", True), ("openai/gpt-6-luna", True),
    ("meta-llama/Llama-3.1-8B-Instruct", False), ("my-deployment", False), ("", False), (None, False),
])
def test_openai_reasoning_detection_is_forward_looking(model, reasoning):
    assert model_compat.is_openai_reasoning_model(model) is reasoning


def test_openai_params_for_legacy_and_reasoning_models():
    assert model_compat.openai_chat_params("gpt-4.1", 300, 0.0) == {"max_tokens": 300, "temperature": 0.0}
    params = model_compat.openai_chat_params("gpt-6-luna", 300, 0.0)
    # Reasoning tokens count against the cap, so tiny caps are raised.
    assert params == {"max_completion_tokens": model_compat.OPENAI_REASONING_MIN_OUTPUT_TOKENS}
    assert model_compat.openai_chat_params("gpt-6-luna", 64000, 0.0) == {"max_completion_tokens": 64000}


@pytest.mark.parametrize("model, thinks", [
    ("claude-sonnet-4-6", False), ("claude-haiku-4-5", False), ("claude-opus-4-8", False),
    ("claude-sonnet-5", True), ("claude-sonnet-5-5", True), ("claude-opus-5-5", True),
    ("claude-haiku-5-5", True), ("claude-fable-5-2", True), ("some-future-alias", True),
])
def test_anthropic_thinking_default_and_budget(model, thinks):
    assert model_compat.anthropic_thinks_by_default(model) is thinks
    budget = model_compat.output_token_budget("anthropic", model, 300)
    assert budget == (model_compat.ANTHROPIC_THINKING_MIN_OUTPUT_TOKENS if thinks else 300)


# ── Retry mechanics ───────────────────────────────────────────────────

def test_rejected_temperature_is_dropped_once_and_remembered():
    calls = []

    def call(params):
        calls.append(dict(params))
        if "temperature" in params:
            raise BadRequest("Unsupported value: 'temperature' does not support 0.1 with this model.",
                             param="temperature")
        return "done"

    assert call_with_param_fallback("openai", "new-model", {"temperature": 0.1, "max_tokens": 50}, call) == "done"
    assert calls == [{"temperature": 0.1, "max_tokens": 50}, {"max_tokens": 50}]
    assert model_compat.learned_params("openai", "new-model") == {"temperature": None}

    # Same session, same model: no failing first attempt any more.
    calls.clear()
    call_with_param_fallback("openai", "new-model", {"temperature": 0.1, "max_tokens": 50}, call)
    assert calls == [{"max_tokens": 50}]
    # Other models are unaffected.
    assert model_compat.learned_params("openai", "gpt-4.1") == {}


def test_max_tokens_is_renamed_not_dropped():
    def call(params):
        if "max_tokens" in params:
            raise BadRequest("Unsupported parameter: 'max_tokens' is not supported with this model. "
                             "Use 'max_completion_tokens' instead.")
        return params

    assert call_with_param_fallback("azure", "my-deployment", {"max_tokens": 300}, call) == {
        "max_completion_tokens": 300}
    assert model_compat.learned_params("azure", "my-deployment") == {"max_tokens": "max_completion_tokens"}


def test_max_completion_tokens_is_renamed_back_for_old_servers():
    def call(params):
        if "max_completion_tokens" in params:
            raise BadRequest("Unrecognized request argument supplied: max_completion_tokens")
        return params

    assert call_with_param_fallback("vllm", "gpt-9-local", {"max_completion_tokens": 300}, call) == {
        "max_tokens": 300}


def test_two_rejected_params_are_handled_in_sequence():
    client = _ScriptedChat({
        "max_tokens": "Unsupported parameter: 'max_tokens'. Use 'max_completion_tokens' instead.",
        "temperature": "Unsupported value: 'temperature' does not support 0.0 with this model.",
    })
    response = openai_chat_completion(client, "azure", "prod-reasoner", [{"role": "user", "content": "hi"}], 300, 0.0)

    assert response.choices[0].message.content == "ok"
    assert len(client.calls) == 3
    final = client.calls[-1]
    assert final["max_completion_tokens"] == 300
    assert "max_tokens" not in final and "temperature" not in final
    assert final["model"] == "prod-reasoner"


@pytest.mark.parametrize("error", [
    BadRequest("Incorrect API key provided", status_code=401),
    BadRequest("The model `nope` does not exist", status_code=404),
    BadRequest("Rate limit reached", status_code=429),
    BadRequest("messages: field required"),
    BadRequest("max_tokens is too large: 99999. This model supports at most 16384 completion tokens."),
    ValueError("something unrelated to temperature"),
])
def test_other_errors_are_raised_unchanged_without_retry(error):
    calls = []

    def call(params):
        calls.append(params)
        raise error

    with pytest.raises(type(error)) as raised:
        call_with_param_fallback("openai", "m", {"temperature": 0.1, "max_tokens": 10}, call)
    assert raised.value is error
    assert len(calls) == 1
    assert model_compat.learned_params("openai", "m") == {}


def test_a_param_is_retried_only_once():
    calls = []

    def call(params):
        calls.append(dict(params))
        raise BadRequest("temperature is not supported")

    with pytest.raises(BadRequest):
        call_with_param_fallback("openai", "m", {"temperature": 0.1}, call)
    assert calls == [{"temperature": 0.1}, {}]


def test_google_camel_case_field_names_are_recognised():
    error = BadRequest("Invalid JSON payload: Unknown name maxOutputTokens", status_code=400)
    assert model_compat.rejected_param(error, {"max_output_tokens": 10, "temperature": 0}) == "max_output_tokens"


# ── Providers ─────────────────────────────────────────────────────────

def test_openai_provider_new_model_gets_current_params_and_default_is_current():
    client = _ScriptedChat({})
    provider = OpenAIProvider({"api_key": "k", "model": "gpt-7-nova", "temperature": 0.1})
    provider.client = client
    assert provider._call_llm("hi") == "ok"
    sent = client.calls[0]
    assert sent["model"] == "gpt-7-nova"
    assert "max_tokens" not in sent and "temperature" not in sent
    assert sent["max_completion_tokens"] >= provider.max_tokens


def test_openai_provider_legacy_model_keeps_temperature():
    client = _ScriptedChat({})
    provider = OpenAIProvider({"api_key": "k", "model": "gpt-4.1", "temperature": 0.1})
    provider.client = client
    provider._call_llm("hi")
    assert client.calls[0]["max_tokens"] == provider.max_tokens
    assert client.calls[0]["temperature"] == 0.1


def test_azure_provider_arbitrary_deployment_name_recovers():
    client = _ScriptedChat({
        "max_tokens": "Unsupported parameter: 'max_tokens' is not supported with this model. "
                      "Use 'max_completion_tokens' instead.",
    })
    provider = AzureProvider({"api_key": "k", "endpoint": "https://r.openai.azure.com", "model": "team-o-series"})
    provider.client = client
    assert provider._call_llm("hi") == "ok"
    assert "max_completion_tokens" in client.calls[-1]


def test_azure_api_version_supports_max_completion_tokens(monkeypatch):
    monkeypatch.delenv("AZURE_OPENAI_API_VERSION", raising=False)
    # max_completion_tokens arrived in 2024-09-01-preview; 2024-02-01 lacks it.
    assert azure_api_version() >= "2024-10-21"
    monkeypatch.setenv("AZURE_OPENAI_API_VERSION", "2025-04-01-preview")
    assert azure_api_version() == "2025-04-01-preview"
    assert azure_api_version({"api_version": "2030-01-01"}) == "2030-01-01"


class _AnthropicMessages:
    def __init__(self, blocks, reject_temperature=False):
        self.blocks = blocks
        self.reject_temperature = reject_temperature
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        if self.reject_temperature and "temperature" in (kwargs.get("extra_body") or {}):
            raise BadRequest("temperature: Extra inputs are not permitted")
        return SimpleNamespace(
            content=self.blocks,
            stop_reason="end_turn",
            usage=SimpleNamespace(input_tokens=1, output_tokens=1),
        )


def test_anthropic_reads_text_after_thinking_blocks_and_raises_small_caps():
    messages = _AnthropicMessages([
        SimpleNamespace(type="thinking", thinking="", signature="sig"),
        SimpleNamespace(type="text", text="[1] A. Author. "),
        SimpleNamespace(type="text", text="Title. 2026."),
    ])
    provider = AnthropicProvider({"api_key": "k", "model": "claude-sonnet-5-5", "temperature": 0.1})
    provider.client = SimpleNamespace(messages=messages)

    # content[0] is a thinking block on models that think by default.
    assert provider._call_llm("extract") == "[1] A. Author. Title. 2026."
    sent = messages.calls[0]
    assert "extra_body" not in sent and "temperature" not in sent
    assert sent["max_tokens"] >= model_compat.ANTHROPIC_THINKING_MIN_OUTPUT_TOKENS


def test_anthropic_drops_temperature_when_the_api_version_rejects_it():
    messages = _AnthropicMessages([SimpleNamespace(type="text", text="ok")], reject_temperature=True)
    provider = AnthropicProvider({"api_key": "k", "model": "claude-sonnet-4-6", "temperature": 0.1})
    provider.client = SimpleNamespace(messages=messages)

    assert provider._call_llm("hi") == "ok"
    assert messages.calls[0]["extra_body"] == {"temperature": 0.1}
    assert "extra_body" not in messages.calls[1]
    # Remembered: the next call does not pay for a failing request.
    provider._call_llm("hi again")
    assert len(messages.calls) == 3 and "extra_body" not in messages.calls[2]


def test_google_provider_retries_without_rejected_generation_param():
    calls = []

    def generate_content(model, contents, config):
        calls.append(config)
        if "temperature" in config:
            raise BadRequest("Invalid value at 'generation_config.temperature'", status_code=400)
        return SimpleNamespace(
            candidates=[SimpleNamespace(content=SimpleNamespace(parts=[SimpleNamespace(text="ok")]))],
            text="ok",
            usage_metadata=None,
        )

    provider = GoogleProvider({"api_key": "k", "model": "gemini-9-ultra"})
    provider.client = SimpleNamespace(models=SimpleNamespace(generate_content=generate_content))

    assert provider._call_llm("hi") == "ok"
    assert "temperature" in calls[0] and "temperature" not in calls[1]
    assert calls[1]["max_output_tokens"] == provider.max_tokens
    assert "system_instruction" in calls[1]


def test_hallucination_verifier_shares_the_tolerant_call_path():
    from refchecker.llm.hallucination_verifier import LLMHallucinationVerifier

    client = _ScriptedChat({"temperature": "Unsupported value: 'temperature'"})
    verifier = LLMHallucinationVerifier.__new__(LLMHallucinationVerifier)
    verifier.provider = "azure"
    verifier.model = "custom-deployment"
    verifier.client = client

    text, urls = verifier._call_openai_chat("system", "user")
    assert text == "ok" and urls == []
    assert "temperature" not in client.calls[-1]


def test_ai_detection_judge_accepts_any_model_id():
    from refchecker.ai_detection.llm_backend import LLMJudgeBackend

    backend = LLMJudgeBackend(provider="openai", api_key="k", model="gpt-99-unreleased")
    assert backend.model == "gpt-99-unreleased"
    client = _ScriptedChat({})
    backend.client = client
    backend._track = lambda response: None
    assert backend._call("system", "user") == "ok"
    assert "max_completion_tokens" in client.calls[0] and "temperature" not in client.calls[0]


def test_openai_clients_construct_with_the_installed_sdk():
    """httpx.Timeout is rejected by httpx2-based openai releases (TypeError),
    which left the provider and the verifier without a client."""
    pytest.importorskip("openai")
    from refchecker.llm.hallucination_verifier import LLMHallucinationVerifier
    from refchecker.llm.providers import ChatGPTProvider

    assert OpenAIProvider({"api_key": "k"}).is_available()
    assert ChatGPTProvider({"api_key": "k"}).is_available()
    assert LLMHallucinationVerifier(provider="openai", api_key="k").available
