"""Stopping a run before its end: SIGTERM, ``--max-runtime`` and a second signal.

A run over a list of papers is *asked* to stop: no new reference is started,
those being looked up get :data:`STOP_GRACE_SECONDS` to finish, and what was
checked is saved. The program then ends with ``EXIT_CODE_STOPPED``. A second
signal ends it at once, like Ctrl-C.

A check of a single paper has nothing to continue from, so it is interrupted
like Ctrl-C and only the exit code differs.
"""

from __future__ import annotations

import contextlib
import os
import re
import signal
import sys
import threading
import time
from typing import Any, Iterator, List, Optional

#: References being looked up when a run is asked to stop may take this long to
#: finish. Shorter than what schedulers and containers usually allow between
#: SIGTERM and SIGKILL (10 to 30 s). What does not finish is looked up again on resume.
STOP_GRACE_SECONDS = 8.0

REASON_CANCELLED = 'cancelled'      # the web app's Stop button
REASON_SIGTERM = 'sigterm'
REASON_MAX_RUNTIME = 'max_runtime'
REASON_TEXT = {
    REASON_CANCELLED: 'the Stop button',
    REASON_SIGTERM: 'a termination signal',
    REASON_MAX_RUNTIME: '--max-runtime',
}


class RunStopped(Exception):
    """The run was asked to stop before this piece of work was finished."""


_DURATION_RE = re.compile(r'(?:(\d+(?:\.\d+)?)h)?(?:(\d+(?:\.\d+)?)m)?(?:(\d+(?:\.\d+)?)s)?')


def parse_duration(text: Any) -> float:
    """Seconds in ``2h``, ``90m``, ``1h30m`` or ``45s``; a bare number is minutes."""
    value = str(text).strip().lower().replace(' ', '')
    if re.fullmatch(r'\d+(?:\.\d+)?', value):
        seconds = float(value) * 60
    else:
        match = _DURATION_RE.fullmatch(value)
        if not value or not match:
            raise ValueError(f'{text!r} is not a time: use for example 2h, 90m, 1h30m or 45s (a plain number is minutes)')
        hours, minutes, rest = (float(part or 0) for part in match.groups())
        seconds = hours * 3600 + minutes * 60 + rest
    if seconds <= 0:
        raise ValueError('the time must be longer than 0')
    return seconds


class StopControl:
    """Why and when this run should stop. :meth:`should_stop` gives the reason, or None."""

    def __init__(self, max_runtime: Optional[float] = None, started: Optional[float] = None) -> None:
        self.reason: Optional[str] = None
        started = time.monotonic() if started is None else started
        self.deadline = started + max_runtime if max_runtime else None

    def should_stop(self) -> Optional[str]:
        if self.reason is None and self.deadline is not None and time.monotonic() >= self.deadline:
            self.reason = REASON_MAX_RUNTIME
        return self.reason

    def _on_signal(self, _number: int, _frame: Any) -> None:
        if self.reason is not None or self._interrupting:
            self.reason = self.reason or REASON_SIGTERM
            raise KeyboardInterrupt
        self.reason = REASON_SIGTERM
        # os.write: print() is not safe inside a signal handler.
        with contextlib.suppress(OSError, ValueError):
            os.write(sys.__stderr__.fileno(), (
                '\n[refchecker] Asked to stop: finishing the references being looked up '
                f'(at most {STOP_GRACE_SECONDS:.0f} s), then saving. A second signal stops at once.\n').encode())

    _interrupting = False

    @contextlib.contextmanager
    def active(self, resumable: bool) -> Iterator['StopControl']:
        """Handle the signals while a run is going. Without *resumable* a stop acts like Ctrl-C.

        Windows never delivers SIGTERM to a program; there Ctrl-Break and closing
        the console window (SIGBREAK) ask for the same stop.
        """
        self._interrupting = not resumable
        previous: List[Any] = []
        timer = None
        if threading.current_thread() is threading.main_thread():
            for name in ('SIGTERM', 'SIGBREAK'):
                number = getattr(signal, name, None)
                if number is not None and signal.getsignal(number) is not signal.SIG_IGN:
                    previous.append((number, signal.signal(number, self._on_signal)))
        if self.deadline is not None and not resumable:
            timer = threading.Timer(max(0.0, self.deadline - time.monotonic()), self._interrupt_at_deadline)
            timer.daemon = True
            timer.start()
        try:
            yield self
        finally:
            if timer is not None:
                timer.cancel()
            for number, handler in previous:
                signal.signal(number, handler if handler is not None else signal.SIG_DFL)

    def _interrupt_at_deadline(self) -> None:
        import _thread
        if self.should_stop():
            _thread.interrupt_main()
