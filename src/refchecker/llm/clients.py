"""OpenAI-compatible clients (OpenAI, Azure OpenAI, vLLM) built one way.

Extraction, the hallucination check, the chat and the settings test all take
their client from here, so an endpoint that works in one works in the others.
"""

from __future__ import annotations

import os
import re
from typing import Any, Dict, Optional

from refchecker.config.settings import shared_server

_COMPLETIONS = re.compile(r'/(?:chat/completions|completions|responses|models)$')

AZURE_API_VERSION_DEFAULT = '2024-10-21'


def _no_redirects() -> Dict[str, Any]:
    """On a server with several accounts an endpoint is checked before use, so it may not point elsewhere later."""
    if not shared_server():
        return {}
    import openai

    return {'http_client': openai.DefaultHttpxClient(follow_redirects=False)}


def clean_endpoint(endpoint: Optional[str]) -> str:
    """The endpoint without query, trailing slash or operation path."""
    base = (endpoint or '').strip().split('?', 1)[0].rstrip('/')
    return _COMPLETIONS.sub('', base).rstrip('/')


def vllm_root(endpoint: Optional[str]) -> str:
    """Server root of a vLLM-style endpoint typed with or without ``/v1``."""
    return re.sub(r'/v\d+$', '', clean_endpoint(endpoint))


def vllm_base_url(endpoint: Optional[str]) -> str:
    base = clean_endpoint(endpoint)
    return base if re.search(r'/v\d+$', base) else f'{base}/v1'


def azure_resource(endpoint: Optional[str]) -> str:
    """``https://name.openai.azure.com`` from any URL the Azure portal shows for it."""
    return re.sub(r'/openai(?:/.*)?$', '', clean_endpoint(endpoint))


def is_azure_v1(endpoint: Optional[str]) -> bool:
    return bool(re.search(r'/openai/v1(?:/|$)', clean_endpoint(endpoint)))


def azure_api_version(config: Optional[Dict[str, Any]] = None) -> str:
    """Azure OpenAI data-plane API version for the deployment routes.

    ``2024-02-01`` predates ``max_completion_tokens`` (added in
    2024-09-01-preview), so reasoning-model deployments could not be called.
    Override with ``api_version`` in the config or ``AZURE_OPENAI_API_VERSION``.
    """
    return ((config or {}).get('api_version') or os.getenv('AZURE_OPENAI_API_VERSION')
            or AZURE_API_VERSION_DEFAULT)


def openai_client(provider: str, api_key: Optional[str], endpoint: Optional[str] = None, *,
                  config: Optional[Dict[str, Any]] = None, read_timeout: float = 120.0,
                  connect_timeout: float = 10.0, max_retries: int = 2):
    """Client for chat completions on *provider* (``openai``, ``azure`` or ``vllm``).

    The SDK itself retries 408, 409, 429, 5xx and lost connections
    *max_retries* times with back-off, and no other error.
    """
    import openai

    # openai.Timeout is the type the installed SDK accepts (httpx or httpx2).
    kwargs: Dict[str, Any] = {'timeout': openai.Timeout(read_timeout, connect=connect_timeout), 'max_retries': max_retries}
    if provider == 'azure':
        if not endpoint:
            raise ValueError('Azure OpenAI needs the endpoint of your resource')
        if not is_azure_v1(endpoint):
            return openai.AzureOpenAI(api_key=api_key, api_version=azure_api_version(config),
                                      azure_endpoint=azure_resource(endpoint), **_no_redirects(), **kwargs)
        return azure_v1_client(api_key, endpoint, **kwargs)
    if provider == 'vllm':
        # A local server usually needs no key, but the SDK insists on one.
        return openai.OpenAI(api_key=api_key or 'EMPTY', base_url=vllm_base_url(endpoint or 'http://localhost:8000'), **kwargs)
    if endpoint:
        kwargs.update(base_url=clean_endpoint(endpoint), **_no_redirects())
    return openai.OpenAI(api_key=api_key, **kwargs)


def azure_v1_client(api_key: Optional[str], endpoint: str, **kwargs: Any):
    """Client for Azure's ``/openai/v1/`` routes, which include the Responses API.

    https://learn.microsoft.com/en-us/azure/foundry/openai/how-to/web-search
    """
    import openai

    return openai.OpenAI(api_key=api_key, base_url=f'{azure_resource(endpoint)}/openai/v1/', **_no_redirects(), **kwargs)
