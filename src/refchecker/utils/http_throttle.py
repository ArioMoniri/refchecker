"""Per-host request spacing and retry delays shared by every HTTP source.

One process-wide :data:`HOST_THROTTLE` spaces requests to the same host across
all threads (bulk paper workers, reference workers, the web server's runs).
NCBI E-utilities, Crossref, OpenAlex and Semantic Scholar all go through it,
so one research run stays within one budget per host however many workers
it uses.

:func:`retry_delay` is the shared back-off rule after a 429 / 5xx / timeout:
the server's ``Retry-After`` when it sends one, otherwise exponential back-off
with full jitter.

Clock and sleep are injectable so tests never sleep for real.
"""

from __future__ import annotations

import email.utils
import random
import threading
import time
from typing import Any, Callable, Dict, Optional


class HostThrottle:
    """Minimum spacing between requests to the same host, across threads.

    ``wait(host, interval)`` reserves the next free slot for *host* and sleeps
    until it. ``defer(host, seconds)`` pushes the next free slot back, so a
    rate-limit answer seen by one thread pauses every thread that uses the
    host (the server's ``Retry-After`` applies to the client, not to one
    request).
    """

    def __init__(self, clock: Optional[Callable[[], float]] = None,
                 sleep: Optional[Callable[[float], None]] = None) -> None:
        self._lock = threading.Lock()
        self._next_allowed: Dict[str, float] = {}
        self.clock = clock or time.monotonic
        self.sleep = sleep or time.sleep

    def wait(self, host: str, min_interval: float) -> float:
        """Block until *host* may be called again. Returns the time slept."""
        with self._lock:
            now = self.clock()
            slot = max(now, self._next_allowed.get(host, 0.0))
            self._next_allowed[host] = slot + max(0.0, float(min_interval or 0.0))
        delay = slot - now
        if delay > 0:
            self.sleep(delay)
            return delay
        return 0.0

    def defer(self, host: str, seconds: float) -> None:
        """No request to *host* before ``now + seconds`` (from any thread)."""
        if not seconds or seconds <= 0:
            return
        with self._lock:
            until = self.clock() + float(seconds)
            if until > self._next_allowed.get(host, 0.0):
                self._next_allowed[host] = until

    def reset(self, host: Optional[str] = None) -> None:
        with self._lock:
            if host is None:
                self._next_allowed.clear()
            else:
                self._next_allowed.pop(host, None)


#: The one throttle every source shares (see module docstring).
HOST_THROTTLE = HostThrottle()


def parse_retry_after(value: Any, now: Optional[float] = None) -> Optional[float]:
    """Seconds to wait from a ``Retry-After`` header (delta-seconds or HTTP date)."""
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        return max(0.0, float(text))
    except ValueError:
        pass
    try:
        parsed = email.utils.parsedate_to_datetime(text)
    except (TypeError, ValueError, IndexError):
        return None
    if parsed is None:
        return None
    current = time.time() if now is None else now
    return max(0.0, parsed.timestamp() - current)


def retry_delay(attempt: int, retry_after: Any = None, *, base: float = 1.0, cap: float = 60.0,
                rng: Optional[random.Random] = None) -> float:
    """Seconds to wait before retry number *attempt* (0-based).

    Honours ``Retry-After`` (capped at *cap*) when given; otherwise
    exponential back-off ``base * 2**attempt`` with full jitter, between half
    and all of that value, capped at *cap*.
    """
    hinted = parse_retry_after(retry_after)
    if hinted is not None:
        return min(hinted, cap)
    ceiling = min(cap, base * (2 ** max(0, attempt)))
    draw = (rng or random).random()
    return ceiling * (0.5 + 0.5 * draw)
