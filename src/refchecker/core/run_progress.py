"""How far a run over a list of papers is: references done and known, and the time left.

Counts cover the whole run, also what earlier sessions finished. The speed is
that of this session only, over the last :data:`WINDOW_SECONDS`.
"""

from __future__ import annotations

import threading
import time
from collections import deque
from typing import Callable, Deque, Dict, List, Mapping, Optional, Tuple

#: The speed is measured over this many seconds.
WINDOW_SECONDS = 600.0
#: No time left is given before this many references were looked up in the session.
ETA_MIN_REFERENCES = 20
#: A progress line is written at least this often, also when nothing finished.
LINE_SECONDS = 60.0
#: Live counters for an embedding host (the web app) at most this often.
CALLBACK_SECONDS = 2.0


def format_eta(seconds: Optional[float]) -> str:
    if seconds is None:
        return ''
    return f' eta {int(seconds // 3600):d}h{int(seconds % 3600 // 60):02d}m{int(seconds % 60):02d}s'


class Throughput:
    """References per second over a moving window."""

    def __init__(self, clock: Callable[[], float] = time.perf_counter) -> None:
        self.clock = clock
        self.looked_up = 0
        self._started: Optional[float] = None
        self._events: Deque[Tuple[float, int]] = deque()
        self._in_window = 0

    def start(self) -> None:
        if self._started is None:
            self._started = self.clock()

    def add(self, count: int = 1, looked_up: bool = True) -> None:
        """*looked_up* is False for results that were at hand: they count for the speed, not as evidence of it."""
        self.start()
        self._events.append((self.clock(), count))
        self._in_window += count
        if looked_up:
            self.looked_up += count

    def eta_seconds(self, remaining: float) -> Optional[float]:
        """Time for *remaining* references, or None while there is too little to go by."""
        if remaining <= 0 or self._started is None or self.looked_up < ETA_MIN_REFERENCES:
            return None
        now = self.clock()
        while self._events and self._events[0][0] < now - WINDOW_SECONDS:
            self._in_window -= self._events.popleft()[1]
        span = min(now - self._started, WINDOW_SECONDS)
        if span <= 0 or self._in_window <= 0:
            return None
        return remaining * span / self._in_window


class RunProgress:
    """Reference counts of a run, per paper."""

    def __init__(self, clock: Callable[[], float] = time.perf_counter) -> None:
        self.speed = Throughput(clock)
        self._lock = threading.Lock()
        self._papers: Dict[str, List[int]] = {}     # spec -> [done, known]
        self.reused = 0                             # of unfinished papers, from an earlier session

    def restore(self, finished: Mapping[str, int], unfinished: Mapping[str, Tuple[int, int]]) -> None:
        """Start from what earlier sessions finished: papers, and references of unfinished papers."""
        with self._lock:
            self._papers = {spec: [count, count] for spec, count in finished.items()}
            self._papers.update({spec: list(counts) for spec, counts in unfinished.items() if spec not in self._papers})

    def open_paper(self, spec: str, known: int, reused: int = 0) -> None:
        """The reference list of *spec* was read; *reused* of its results are at hand."""
        with self._lock:
            self.speed.start()
            self._papers[spec] = [reused, known]
            self.reused += reused

    def add(self, spec: str, count: int = 1, looked_up: bool = True) -> None:
        with self._lock:
            counts = self._papers.get(spec)
            if counts is not None and count > 0:
                counts[0] = min(counts[1], counts[0] + count)
                self.speed.add(count, looked_up)

    def finish_paper(self, spec: str, references: int) -> None:
        with self._lock:
            self._papers[spec] = [references, references]

    @property
    def done(self) -> int:
        with self._lock:
            return sum(counts[0] for counts in self._papers.values())

    @property
    def known(self) -> int:
        with self._lock:
            return sum(counts[1] for counts in self._papers.values())

    def eta_seconds(self, total_papers: int) -> Optional[float]:
        """Time left. Papers whose list was not read yet count with the average length so far."""
        with self._lock:
            if not self._papers:
                return None
            done = sum(counts[0] for counts in self._papers.values())
            known = sum(counts[1] for counts in self._papers.values())
            unread = max(0, total_papers - len(self._papers))
            return self.speed.eta_seconds(known - done + unread * known / len(self._papers))
