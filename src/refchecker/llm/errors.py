"""What went wrong in a provider call, in one place.

Every path (extraction, hallucination check, chat, settings test) classifies a
provider error here, so the same failure reads the same everywhere, and no
error text is logged or shown before API keys are removed from it.
"""

from __future__ import annotations

import re
from typing import Any, NamedTuple, Optional

from .model_compat import _status_code, is_bad_request

AUTH = 'auth'
MODEL_NOT_FOUND = 'model_not_found'
QUOTA = 'quota'
RATE_LIMIT = 'rate_limit'
TIMEOUT = 'timeout'
CONNECTION = 'connection'
SERVER = 'server'
BAD_REQUEST = 'bad_request'
OTHER = 'other'

_MESSAGES = {
    AUTH: 'The provider did not accept the API key.',
    MODEL_NOT_FOUND: 'The provider did not find this model at this endpoint. Check the model name and the endpoint.',
    QUOTA: 'The provider reports that the quota or credit is used up.',
    RATE_LIMIT: 'The provider is limiting requests. Wait a moment and try again.',
    TIMEOUT: 'The provider did not answer in time.',
    CONNECTION: 'The provider could not be reached. Check the endpoint and the network.',
    SERVER: 'The provider had an internal error. Try again later.',
    BAD_REQUEST: 'The provider rejected the request.',
    OTHER: 'The call to the provider failed.',
}
#: Every further call would fail the same way.
_FATAL = frozenset({AUTH, MODEL_NOT_FOUND, QUOTA})
_RETRYABLE = frozenset({RATE_LIMIT, TIMEOUT, CONNECTION, SERVER})


class ProviderFailure(NamedTuple):
    kind: str
    message: str
    status: Optional[int]

    @property
    def fatal(self) -> bool:
        return self.kind in _FATAL

    @property
    def retryable(self) -> bool:
        return self.kind in _RETRYABLE


def _kind(error: BaseException) -> str:
    status = _status_code(error) if isinstance(error, Exception) else None
    # Newer SDKs keep the provider's code out of the message.
    text = ' '.join(str(part) for part in (error, getattr(error, 'code', ''), getattr(error, 'type', ''),
                                           getattr(error, 'body', '') or '')).lower()
    name = type(error).__name__.lower()
    if ('insufficient_quota' in text or 'credit balance is too low' in text or 'billing_hard_limit' in text
            or status == 402):
        return QUOTA
    if (status in (401, 403) or 'invalid api key' in text or 'invalid_api_key' in text or 'api_key_invalid' in text
            or 'api key not valid' in text or 'invalid x-api-key' in text or 'authenticationerror' in name):
        return AUTH
    if (status in (404, 410) or 'model_not_found' in text or 'deploymentnotfound' in text
            or re.search(r'\bmodel\b.{0,120}\b(?:does not exist|not found)', text)):
        return MODEL_NOT_FOUND
    if status == 429 or 'ratelimit' in name or (status is None and ('rate limit' in text or 'resource_exhausted' in text)):
        return RATE_LIMIT
    if status in (408, 504) or 'timeout' in name or (status is None and 'timed out' in text):
        return TIMEOUT
    if status is not None and status >= 500:
        return SERVER
    if 'connection' in name or 'connect' in name or (status is None and 'connection' in text):
        return CONNECTION
    if isinstance(error, Exception) and is_bad_request(error):
        return BAD_REQUEST
    return OTHER


def classify(error: BaseException) -> ProviderFailure:
    """Kind, a message for the user, and the HTTP status if there was one."""
    kind = _kind(error)
    message = _MESSAGES[kind]
    if kind in (BAD_REQUEST, OTHER):
        detail = redact_secrets(_detail(error))
        if detail:
            message = f'{message} {detail}'
    return ProviderFailure(kind, message, _status_code(error) if isinstance(error, Exception) else None)


def _detail(error: BaseException, limit: int = 300) -> str:
    """The provider's own sentence when the SDK exposes it, else the error text."""
    body: Any = getattr(error, 'body', None)
    if isinstance(body, dict):
        inner = body.get('error', body)
        if isinstance(inner, dict) and isinstance(inner.get('message'), str):
            return inner['message'][:limit]
    return ' '.join(str(error).split())[:limit]


_SECRET_PATTERNS = (
    # sk-..., sk-ant-..., gsk_..., AIza..., hf_...
    re.compile(r'\b(?:sk|pk|rk|gsk|hf|xai)[-_][A-Za-z0-9_\-*.]{6,}'),
    re.compile(r'\bAIza[0-9A-Za-z_\-]{10,}'),
    re.compile(r'(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=\-]{8,}'),
    # Header, JSON and query spellings of a key.
    re.compile(r'(?i)((?:x-)?(?:goog-)?api[-_ ]?key(?:\s+provided)?["\']?\s*[:=]\s*["\']?)(?!\[key removed\])[^\s"\'&,;}]{4,}'),
    re.compile(r'(?i)([?&](?:key|token|access_token)=)[^\s"\'&]{4,}'),
)


def _keep_label(match: 're.Match[str]') -> str:
    label = match.group(1)
    return f'{label} [key removed]' if label[-1:].isalpha() else f'{label}[key removed]'


def redact_secrets(text: Any, *secrets: Optional[str]) -> str:
    """*text* without API keys: the given ones and anything that looks like one."""
    result = str(text)
    for secret in secrets:
        if secret and len(secret) >= 4:
            result = result.replace(secret, '[key removed]')
    for pattern in _SECRET_PATTERNS:
        if pattern.groups:
            result = pattern.sub(_keep_label, result)
        else:
            result = pattern.sub('[key removed]', result)
    return result


def log_text(error: BaseException, *secrets: Optional[str]) -> str:
    """One log line for *error*, without keys."""
    return redact_secrets(f'{type(error).__name__}: {" ".join(str(error).split())[:500]}', *secrets)
