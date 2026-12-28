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

import contextlib
import email.utils
import random
import threading
import time
from typing import Any, Callable, Dict, Iterator, Optional


class HostThrottle:
    """Minimum spacing between requests to the same host, across threads.

    ``wait(host, interval)`` reserves the next free slot for *host* and sleeps
    until it. ``defer(host, seconds)`` pushes the next free slot back, so a
    rate-limit answer seen by one thread pauses every thread that uses the
    host (the server's ``Retry-After`` applies to the client, not to one
    request). A thread that had already reserved a slot inside the new pause
    reserves again after the pause, so no request is sent while it lasts.

    The pause is per host: it never delays a request to another host.
    ``pause_remaining(host)`` tells a caller that would rather do something
    else first (ask another source) that *host* is paused, without waiting.
    """

    def __init__(self, clock: Optional[Callable[[], float]] = None,
                 sleep: Optional[Callable[[float], None]] = None) -> None:
        self._lock = threading.Lock()
        self._next_allowed: Dict[str, float] = {}
        # End of the latest pause per host, and a counter bumped by every
        # defer() so a sleeping thread can tell that a pause began meanwhile.
        self._paused_until: Dict[str, float] = {}
        self._pause_generation: Dict[str, int] = {}
        self.clock = clock or time.monotonic
        self.sleep = sleep or time.sleep

    def wait(self, host: str, min_interval: float) -> float:
        """Block until *host* may be called again. Returns the time slept."""
        interval = max(0.0, float(min_interval or 0.0))
        slept = 0.0
        while True:
            with self._lock:
                now = self.clock()
                slot = max(now, self._next_allowed.get(host, 0.0))
                self._next_allowed[host] = slot + interval
                generation = self._pause_generation.get(host, 0)
            delay = slot - now
            if delay > 0:
                self.sleep(delay)
                slept += delay
            with self._lock:
                if self._pause_generation.get(host, 0) == generation:
                    return slept
                # Another thread was told to back off while this one slept:
                # the slot reserved before the pause may fall inside it.
                if self._paused_until.get(host, 0.0) <= self.clock():
                    return slept

    def defer(self, host: str, seconds: float) -> None:
        """No request to *host* before ``now + seconds`` (from any thread)."""
        if not seconds or seconds <= 0:
            return
        with self._lock:
            until = self.clock() + float(seconds)
            if until > self._next_allowed.get(host, 0.0):
                self._next_allowed[host] = until
            if until > self._paused_until.get(host, 0.0):
                self._paused_until[host] = until
            self._pause_generation[host] = self._pause_generation.get(host, 0) + 1

    def pause_remaining(self, host: str) -> float:
        """Seconds left in *host*'s current pause (0.0 when not paused).

        Only a pause set by :meth:`defer` counts, not ordinary spacing.
        """
        with self._lock:
            remaining = self._paused_until.get(host, 0.0) - self.clock()
        return remaining if remaining > 0 else 0.0

    def reset(self, host: Optional[str] = None) -> None:
        with self._lock:
            if host is None:
                self._next_allowed.clear()
                self._paused_until.clear()
                self._pause_generation.clear()
            else:
                self._next_allowed.pop(host, None)
                self._paused_until.pop(host, None)
                self._pause_generation.pop(host, None)


#: The one throttle every source shares (see module docstring).
HOST_THROTTLE = HostThrottle()


class HostGate:
    """Limit how many requests to one host are in flight, across threads.

    Spacing alone is not enough for a host with a concurrency limit: a slow
    answer overlaps the next request.
    """

    def __init__(self) -> None:
        self._condition = threading.Condition()
        self._active: Dict[str, int] = {}

    @contextlib.contextmanager
    def slot(self, host: str, limit: int) -> Iterator[None]:
        with self._condition:
            self._condition.wait_for(lambda: self._active.get(host, 0) < max(1, limit))
            self._active[host] = self._active.get(host, 0) + 1
        try:
            yield
        finally:
            with self._condition:
                self._active[host] -= 1
                self._condition.notify_all()


HOST_GATE = HostGate()

CROSSREF_HOST = 'api.crossref.org'


@contextlib.contextmanager
def crossref_slot(polite: bool, single_doi: bool) -> Iterator[None]:
    """Hold a Crossref request to the published limits of its pool.

    Public pool: 5 DOI lookups or 1 list request a second, one at a time.
    Polite pool (a contact e-mail is sent): 10 or 3 a second, three at a time.
    https://www.crossref.org/documentation/retrieve-metadata/rest-api/access-and-authentication/
    """
    interval = (0.1 if single_doi else 0.34) if polite else (0.2 if single_doi else 1.0)
    with HOST_GATE.slot(CROSSREF_HOST, 3 if polite else 1):
        HOST_THROTTLE.wait(CROSSREF_HOST, interval)
        yield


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
