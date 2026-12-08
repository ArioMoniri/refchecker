"""Rate-limited, retrying HTTP access to the Semantic Scholar API.

Every Semantic Scholar request in the shared core goes through
:func:`s2_request`: paper lookups by DOI / arXiv id / CorpusId / paperId, the
title match and relevance search endpoints, and the ``/paper/batch`` endpoint
the bulk pipeline uses to pre-resolve identifiers. So the CLI, bulk and web
UI paths make the same calls at the same pace.

Pacing
    Requests are spaced through the process-wide per-host throttle
    (:data:`refchecker.utils.http_throttle.HOST_THROTTLE`, the one the NCBI
    and Crossref/OpenAlex fetchers use), so all worker threads together stay
    under the configured rate. The rate is ``--s2-rps`` (or
    ``REFCHECKER_S2_RPS``); by default 1 request/second with an API key, the
    keyed limit Semantic Scholar grants, and 0.5 request/second without one,
    where every client shares a small anonymous pool.

Retries
    A 429, a 5xx, a timeout or a connection error is retried up to
    ``--s2-max-attempts`` times (default 6). The wait is the server's
    ``Retry-After`` when it sends one, otherwise exponential back-off with
    jitter. A 429 pushes the shared throttle back, so every thread pauses,
    not only the one that saw it. Only when every attempt failed does the
    call raise :class:`S2RequestFailed`, whose ``reason`` becomes
    ``failed(rate_limited | server_error | timeout | error)`` in
    ``source_answers``; a request that recovers is an ordinary answer.
"""

from __future__ import annotations

import logging
import os
import random
import threading
import time
from typing import Any, Callable, Dict, Optional

from refchecker.utils.http_throttle import HOST_THROTTLE, HostThrottle, retry_delay

logger = logging.getLogger(__name__)

S2_HOST = 'api.semanticscholar.org'

#: Semantic Scholar's keyed limit is about 1 request/second.
DEFAULT_RPS_WITH_KEY = 1.0
#: Anonymous clients share one pool; stay well below the keyed rate.
DEFAULT_RPS_WITHOUT_KEY = 0.5
DEFAULT_MAX_ATTEMPTS = 6
#: Longest single wait, whether from Retry-After or back-off.
MAX_RETRY_WAIT = 60.0

FAILURE_RATE_LIMITED = 'rate_limited'
FAILURE_SERVER_ERROR = 'server_error'
FAILURE_TIMEOUT = 'timeout'
FAILURE_ERROR = 'error'

_settings_lock = threading.Lock()
_settings: Dict[str, Optional[float]] = {'rps': None, 'max_attempts': None}

# Overridable in tests (no real sleeps).
_throttle: HostThrottle = HOST_THROTTLE
_sleep: Callable[[float], None] = time.sleep


class S2RequestFailed(Exception):
    """Every attempt failed. ``reason`` is the ``failed(...)`` reason."""

    def __init__(self, reason: str, detail: str = '', attempts: int = 0, status_code: Optional[int] = None) -> None:
        self.reason = reason
        self.detail = detail
        self.attempts = attempts
        self.status_code = status_code
        super().__init__(f'Semantic Scholar {reason} after {attempts} attempt(s)' + (f': {detail}' if detail else ''))


def _env_float(name: str) -> Optional[float]:
    value = os.getenv(name)
    if not value:
        return None
    try:
        return float(value)
    except ValueError:
        logger.warning('Ignoring %s=%r: not a number', name, value)
        return None


def validate_rps(value: Any) -> Optional[float]:
    """Parse an ``--s2-rps`` value. Raises ``ValueError`` when it is not > 0."""
    if value is None or value == '':
        return None
    rps = float(value)
    if not rps > 0:
        raise ValueError('--s2-rps must be greater than 0')
    return rps


def validate_max_attempts(value: Any) -> Optional[int]:
    """Parse an ``--s2-max-attempts`` value. Raises ``ValueError`` when it is not >= 1."""
    if value is None or value == '':
        return None
    attempts = int(value)
    if attempts < 1:
        raise ValueError('--s2-max-attempts must be at least 1')
    return attempts


def configure(rps: Any = None, max_attempts: Any = None) -> None:
    """Set the process-wide rate and attempt budget (None: the default).

    The setting is process-wide because the limit Semantic Scholar enforces is
    per client: in the web server the last research run started sets it.
    """
    with _settings_lock:
        _settings['rps'] = validate_rps(rps)
        _settings['max_attempts'] = validate_max_attempts(max_attempts)


def configured_rps() -> Optional[float]:
    with _settings_lock:
        explicit = _settings['rps']
    return explicit if explicit is not None else _env_float('REFCHECKER_S2_RPS')


def effective_rps(has_key: bool) -> float:
    rps = configured_rps()
    if rps and rps > 0:
        return rps
    return DEFAULT_RPS_WITH_KEY if has_key else DEFAULT_RPS_WITHOUT_KEY


def min_interval(has_key: bool) -> float:
    return 1.0 / effective_rps(has_key)


def max_attempts() -> int:
    with _settings_lock:
        explicit = _settings['max_attempts']
    if explicit:
        return int(explicit)
    env = _env_float('REFCHECKER_S2_MAX_ATTEMPTS')
    return int(env) if env and env >= 1 else DEFAULT_MAX_ATTEMPTS


def describe(has_key: bool) -> Dict[str, Any]:
    """The effective settings, for the run manifest."""
    return {'rps': effective_rps(has_key), 'max_attempts': max_attempts(), 'api_key': bool(has_key)}


def _is_timeout(exc: BaseException) -> bool:
    try:
        import requests
        return isinstance(exc, requests.exceptions.Timeout)
    except Exception:  # pragma: no cover
        return 'timeout' in type(exc).__name__.lower()


def s2_request(
    session: Any,
    method: str,
    url: str,
    *,
    has_key: bool,
    attempts: Optional[int] = None,
    throttle: Optional[HostThrottle] = None,
    sleep: Optional[Callable[[float], None]] = None,
    rng: Optional[random.Random] = None,
    **kwargs: Any,
) -> Any:
    """Send one Semantic Scholar request with pacing and bounded retry.

    *session* is a ``requests.Session`` (or the ``requests`` module) and
    *kwargs* are passed to its ``get`` / ``post``. Returns the response for
    any status that is not retryable (200, 400, 404, 401/403, ...); the caller
    decides what it means. Raises :class:`S2RequestFailed` after the last
    attempt at a 429, a 5xx, a timeout or a connection error.
    """
    throttle = throttle or _throttle
    sleep = sleep or _sleep
    budget = max(1, int(attempts or max_attempts()))
    interval = min_interval(has_key)
    sender = getattr(session, method.lower())
    reason, detail, status = FAILURE_ERROR, '', None
    for attempt in range(budget):
        throttle.wait(S2_HOST, interval)
        try:
            response = sender(url, **kwargs)
        except Exception as exc:  # timeout / connection error
            reason = FAILURE_TIMEOUT if _is_timeout(exc) else FAILURE_ERROR
            detail, status = str(exc), None
            if attempt + 1 < budget:
                wait = retry_delay(attempt, base=max(1.0, interval), cap=MAX_RETRY_WAIT, rng=rng)
                logger.debug('Semantic Scholar %s (%s); retry %d/%d in %.1fs', reason, exc, attempt + 1, budget - 1, wait)
                sleep(wait)
            continue
        code = getattr(response, 'status_code', None)
        if code == 429 or (isinstance(code, int) and code >= 500):
            reason = FAILURE_RATE_LIMITED if code == 429 else FAILURE_SERVER_ERROR
            status, detail = code, f'HTTP {code}'
            if attempt + 1 >= budget:
                continue
            headers = getattr(response, 'headers', None) or {}
            hint = headers.get('Retry-After') if hasattr(headers, 'get') else None
            wait = retry_delay(attempt, hint, base=max(1.0, interval), cap=MAX_RETRY_WAIT, rng=rng)
            logger.debug('Semantic Scholar HTTP %s; retry %d/%d in %.1fs%s', code, attempt + 1, budget - 1, wait,
                         ' (Retry-After)' if hint else '')
            if code == 429:
                # The limit is per client: every thread waits.
                throttle.defer(S2_HOST, wait)
            else:
                sleep(wait)
            continue
        return response
    raise S2RequestFailed(reason, detail, attempts=budget, status_code=status)
