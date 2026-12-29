"""One plain completion call on any configured provider.

``LLMProvider._call_llm`` always sends the reference-extraction instructions
and returns only text, so a cut-off answer looks like a complete one. This
call takes its own instructions and also returns why the model stopped, the
tokens the provider reported and the model id it answered with.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Union

from refchecker.config.settings import DEFAULT_EXTRACTION_MODELS
from refchecker.llm import model_compat, usage_tracker
from refchecker.llm import providers as p

logger = logging.getLogger(__name__)

STOP, LENGTH, REFUSAL = model_compat.STOP, model_compat.LENGTH, model_compat.REFUSAL
FILTERED, UNKNOWN = model_compat.FILTERED, model_compat.UNKNOWN
_finish = model_compat.finish_reason


@dataclass
class LLMReply:
    text: str
    finish_reason: str = UNKNOWN
    input_tokens: Optional[int] = None
    output_tokens: Optional[int] = None
    model: str = ''
    #: Cost the provider library computed for this call; None when it gave none.
    cost_usd: Optional[float] = None
    #: 'sent' value, or why the temperature was not sent.
    temperature: str = ''


#: A single request, or the turns of a chat as ``{'role', 'content'}``.
Conversation = Union[str, List[Dict[str, str]]]


def _messages(user: Conversation) -> List[Dict[str, str]]:
    return [{'role': 'user', 'content': user}] if isinstance(user, str) else list(user)


def _as_text(user: Conversation) -> str:
    """The turns as one text, for calls that take a single input."""
    if isinstance(user, str):
        return user
    if len(user) == 1:
        return user[0]['content']
    return '\n\n'.join(f"{turn['role'].upper()}: {turn['content']}" for turn in user)


class ProviderUnavailable(RuntimeError):
    """The provider has no usable key, client or model."""


def provider_id(provider: Any) -> str:
    """``openai``, ``anthropic``, ... for a provider object."""
    named = getattr(provider, 'provider_id', None)
    return named or type(provider).__name__.replace('Provider', '').lower()


def model_id(provider: Any) -> str:
    return str(getattr(provider, 'model_name', None) or getattr(provider, 'model', None)
               or DEFAULT_EXTRACTION_MODELS.get(provider_id(provider)) or '')


def _tokens(usage: Any, *names: str) -> Optional[int]:
    """Sum of the named counters, or None when the provider sent none of them."""
    values = [getattr(usage, name, None) for name in names]
    numbers = [value for value in values if isinstance(value, int) and not isinstance(value, bool)]
    return sum(numbers) if numbers else None


def _temperature_note(provider: str, model: str, params: dict, value: float) -> str:
    kept = model_compat.apply_learned_params(provider, model, params)
    return f'{value:g}' if 'temperature' in kept else 'not accepted by the model'


def _openai_reply(provider: Any, name: str, model: str, system: str, user: Conversation, max_tokens: int, temperature: float,
                  timeout: float) -> LLMReply:
    response = p.openai_chat_completion(
        provider.client, name, model,
        [{'role': 'system', 'content': system}, *_messages(user)],
        max_tokens, temperature, timeout=timeout)
    p._record_provider_usage(name, model, response, usage_tracker.get_current_flow())
    p._track_openai_usage(response, model)
    choice = response.choices[0]
    finish = _finish(getattr(choice, 'finish_reason', None))
    if getattr(choice.message, 'refusal', None):
        finish = REFUSAL
    usage = getattr(response, 'usage', None)
    return LLMReply(
        choice.message.content or '', finish, _tokens(usage, 'prompt_tokens'), _tokens(usage, 'completion_tokens'),
        str(getattr(response, 'model', '') or model),
        temperature=_temperature_note(name, model, model_compat.openai_chat_params(model, max_tokens, temperature), temperature))


def _anthropic_reply(provider: Any, model: str, system: str, user: Conversation, max_tokens: int, temperature: float,
                     timeout: float) -> LLMReply:
    response = p.anthropic_message(
        provider.client, model, max_tokens, temperature, system=system,
        messages=_messages(user), timeout=timeout)
    p._record_provider_usage('anthropic', model, response, usage_tracker.get_current_flow())
    p._track_anthropic_usage(response, model)
    usage = getattr(response, 'usage', None)
    return LLMReply(
        model_compat.anthropic_text(response), _finish(getattr(response, 'stop_reason', None)),
        _tokens(usage, 'input_tokens', 'cache_creation_input_tokens', 'cache_read_input_tokens'),
        _tokens(usage, 'output_tokens'), str(getattr(response, 'model', '') or model),
        temperature=_temperature_note('anthropic', model, model_compat.anthropic_optional_params(model, temperature), temperature))


def _google_reply(provider: Any, model: str, system: str, user: Conversation, max_tokens: int, temperature: float) -> LLMReply:
    from refchecker.llm.google_retry import extract_google_response_text

    params = {'max_output_tokens': max_tokens, 'temperature': temperature}
    response = p.google_generate_content(provider.client, model, _as_text(user), {'system_instruction': system}, params)
    p._record_provider_usage('google', model, response, usage_tracker.get_current_flow())
    p._track_google_usage(response, model)
    candidates = getattr(response, 'candidates', None) or []
    usage = getattr(response, 'usage_metadata', None)
    return LLMReply(
        extract_google_response_text(response) if candidates else '',
        _finish(getattr(candidates[0], 'finish_reason', None)) if candidates else FILTERED,
        _tokens(usage, 'prompt_token_count'), _tokens(usage, 'candidates_token_count', 'thoughts_token_count'),
        str(getattr(response, 'model_version', '') or model),
        temperature=_temperature_note('google', model, params, temperature))


def _litellm_reply(provider: Any, model: str, system: str, user: Conversation, max_tokens: int, temperature: float,
                   timeout: float) -> LLMReply:
    response = provider.client.completion(
        messages=[{'role': 'system', 'content': system}, *_messages(user)],
        max_tokens=model_compat.litellm_token_budget(model, max_tokens), temperature=temperature, timeout=timeout,
        **p.litellm_call_kwargs(model, provider.api_key, provider.endpoint))
    p._record_provider_usage('litellm', model, response, usage_tracker.get_current_flow())
    p._track_litellm_usage(response, model)
    choice = response.choices[0]
    usage = getattr(response, 'usage', None)
    return LLMReply(
        choice.message.content or '', _finish(getattr(choice, 'finish_reason', None)), _tokens(usage, 'prompt_tokens'),
        _tokens(usage, 'completion_tokens'), str(getattr(response, 'model', '') or model),
        cost_usd=p._litellm_response_cost(response),
        temperature=f'{temperature:g}, dropped by LiteLLM if the model rejects it')


def _chatgpt_reply(provider: Any, model: str, system: str, user: Conversation) -> LLMReply:
    from refchecker.llm.chatgpt_auth import get_access_token, stream_responses_call

    provider.api_key = get_access_token(provider.credential_owner)
    provider.client.api_key = provider.api_key
    # Raises when the stream ends early, so a returned answer is complete.
    text, response, _urls = stream_responses_call(provider.client, model=model, instructions=system, input_text=_as_text(user))
    p._record_provider_usage('chatgpt', model, response, usage_tracker.get_current_flow())
    p._track_openai_usage(response, model)
    usage = getattr(response, 'usage', None)
    return LLMReply(text, STOP, _tokens(usage, 'input_tokens'), _tokens(usage, 'output_tokens'),
                    str(getattr(response, 'model', '') or model), temperature='not sent')


def complete(provider: Any, system: str, user: Conversation, *, max_tokens: int = 8000, temperature: float = 0.0,
             timeout: float = 300.0, flow: str = 'curation') -> LLMReply:
    """Send one request with its own instructions. Provider errors are raised unchanged."""
    custom = getattr(provider, 'complete', None)
    name = provider_id(provider)
    with usage_tracker.FlowScope(flow):
        if callable(custom):
            return custom(system, user, max_tokens=max_tokens)
        if not provider.is_available():
            raise ProviderUnavailable(f'{name} is not set up: check the API key and that its package is installed')
        model = model_id(provider)
        if name in ('openai', 'azure', 'vllm'):
            return _openai_reply(provider, name, model, system, user, max_tokens, temperature, timeout)
        if name == 'anthropic':
            return _anthropic_reply(provider, model, system, user, max_tokens, temperature, timeout)
        if name == 'google':
            return _google_reply(provider, model, system, user, max_tokens, temperature)
        if name == 'litellm':
            return _litellm_reply(provider, model, system, user, max_tokens, temperature, timeout)
        if name == 'chatgpt':
            return _chatgpt_reply(provider, model, system, user)
    raise ProviderUnavailable(f'{name} cannot be used for this')


def error_status(error: BaseException) -> Optional[int]:
    return model_compat._status_code(error) if isinstance(error, Exception) else None
