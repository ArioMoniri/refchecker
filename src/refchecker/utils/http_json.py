"""GET a JSON answer from an API, paced per host, with bounded retry.

Failures are raised as ``requests`` exceptions that carry ``failure_type``, so
the hybrid checker records ``failed(rate_limited | server_error | timeout |
non_json_response)`` and never a negative answer.
"""

from __future__ import annotations

import time
from typing import Any, Dict, Optional
from urllib.parse import urlparse

import requests

from refchecker.utils.http_throttle import HOST_THROTTLE, retry_delay

USER_AGENT = 'RefChecker (https://github.com/markrussinovich/refchecker)'
MAX_ATTEMPTS = 3
_sleep = time.sleep


def _failure(message: str, failure_type: str, response: Any = None) -> requests.exceptions.HTTPError:
    error = requests.exceptions.HTTPError(message, response=response)
    error.failure_type = failure_type
    return error


def unexpected_answer(host: str) -> requests.exceptions.HTTPError:
    """For a JSON body that is an error message or lacks the result list: not a negative answer."""
    return _failure(f'{host} answered without a result list', 'error')


def get_json(url: str, params: Dict[str, Any], *, interval: float, timeout: float = 20.0,
             session: Optional[Any] = None) -> Any:
    host = urlparse(url).netloc
    last: Exception = requests.exceptions.RequestException(f'{host}: request failed')
    for attempt in range(MAX_ATTEMPTS):
        HOST_THROTTLE.wait(host, interval)
        retry_after = None
        try:
            response = (session or requests).get(
                url, params=params, timeout=timeout, headers={'User-Agent': USER_AGENT, 'Accept': 'application/json'})
        except requests.exceptions.RequestException as exc:
            last = exc
        else:
            status = response.status_code
            if status == 200:
                try:
                    return response.json()
                except ValueError as exc:
                    raise _failure(f'{host} did not answer with JSON', 'non_json_response', response) from exc
            if status != 429 and status < 500:
                raise _failure(f'{host}: HTTP {status}', 'error', response)
            last = _failure(f'{host}: HTTP {status}', 'throttled' if status == 429 else 'server_error', response)
            retry_after = response.headers.get('Retry-After') if getattr(response, 'headers', None) else None
        if attempt + 1 < MAX_ATTEMPTS:
            delay = retry_delay(attempt, retry_after, cap=20.0)
            if retry_after:
                HOST_THROTTLE.defer(host, delay)
            _sleep(delay)
    raise last
