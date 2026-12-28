"""Per-check LLM token + cost accumulator.

Lightweight thread-safe singleton keyed by check_id (or 'default' when no
check is in scope). Each provider's `_call_llm` records the usage it
observes from the API response; the FastAPI layer exposes the accumulator
to the frontend so the Summary tab can render an LLM badge showing
tokens + dollars consumed by this check, broken down per flow.

Reset behavior: when a new check starts, `reset(check_id)` clears the
accumulator for that check so the badge starts at 0.
"""
from __future__ import annotations

import threading
from typing import Dict, Optional

from .pricing import estimate_cost_usd  # noqa: F401 - also used through this module

def add_cost_usd(left: Optional[float], right: Optional[float]) -> Optional[float]:
    """A total is unknown if any contributing call has an unknown cost."""
    return None if left is None or right is None else float(left) + float(right)


_lock = threading.Lock()
_state: Dict[str, Dict] = {}

# When a check is running, the FastAPI layer sets this to the current
# check_id so providers that don't know about checks can still attribute
# their calls. Threadlocal so concurrent checks don't bleed into each other.
_current = threading.local()


def set_current_check(check_id: Optional[str]) -> None:
    """Set the active check id for the current thread. Pass None to clear."""
    _current.check_id = check_id


def get_current_check() -> Optional[str]:
    return getattr(_current, "check_id", None)


def recorded_on_this_thread() -> int:
    """How many calls this thread has recorded; lets a caller see whether its call reported usage."""
    return getattr(_current, "recorded", 0)


def _key(check_id: Optional[str]) -> str:
    return str(check_id) if check_id is not None else "default"


def reset(check_id: Optional[str]) -> None:
    """Clear the accumulator for a check. Called at the start of each run."""
    k = _key(check_id)
    with _lock:
        _state[k] = {
            "input_tokens": 0,
            "output_tokens": 0,
            "cost_usd": 0.0,
            "calls": 0,
            "by_flow": {},  # flow -> {input_tokens, output_tokens, cost_usd, calls}
            "by_model": {},  # model -> same shape (without calls breakdown)
        }


def record(
    *,
    check_id: Optional[str] = None,
    model: Optional[str] = None,
    input_tokens: int = 0,
    output_tokens: int = 0,
    flow: str = "other",
    cost_usd: Optional[float] = None,
) -> None:
    """Add one LLM call to the accumulator.

    `flow` is one of: extract | verify | hallucination | suggest | graph |
    reverify | other. Anything not recognised is bucketed under 'other'.
    """
    if input_tokens <= 0 and output_tokens <= 0:
        return
    cost = cost_usd if cost_usd is not None else estimate_cost_usd(model, input_tokens, output_tokens)
    k = _key(check_id if check_id is not None else get_current_check())
    _current.recorded = recorded_on_this_thread() + 1
    with _lock:
        bucket = _state.setdefault(k, {
            "input_tokens": 0, "output_tokens": 0, "cost_usd": 0.0,
            "calls": 0, "by_flow": {}, "by_model": {},
        })
        bucket["input_tokens"] += int(input_tokens)
        bucket["output_tokens"] += int(output_tokens)
        bucket["cost_usd"] = add_cost_usd(bucket["cost_usd"], cost)
        bucket["calls"] += 1
        fb = bucket["by_flow"].setdefault(flow or "other", {
            "input_tokens": 0, "output_tokens": 0, "cost_usd": 0.0, "calls": 0,
        })
        fb["input_tokens"] += int(input_tokens)
        fb["output_tokens"] += int(output_tokens)
        fb["cost_usd"] = add_cost_usd(fb["cost_usd"], cost)
        fb["calls"] += 1
        if model:
            mb = bucket["by_model"].setdefault(model, {
                "input_tokens": 0, "output_tokens": 0, "cost_usd": 0.0,
            })
            mb["input_tokens"] += int(input_tokens)
            mb["output_tokens"] += int(output_tokens)
            mb["cost_usd"] = add_cost_usd(mb["cost_usd"], cost)


def snapshot(check_id: Optional[str]) -> Dict:
    """Return a copy of the accumulator for the given check."""
    k = _key(check_id)
    with _lock:
        bucket = _state.get(k)
        if not bucket:
            return {
                "input_tokens": 0, "output_tokens": 0, "cost_usd": 0.0,
                "calls": 0, "by_flow": {}, "by_model": {},
            }
        # Shallow copy with copied dicts to avoid mutation races
        return {
            "input_tokens": bucket["input_tokens"],
            "output_tokens": bucket["output_tokens"],
            "cost_usd": bucket["cost_usd"],
            "calls": bucket["calls"],
            "by_flow": {k: dict(v) for k, v in bucket["by_flow"].items()},
            "by_model": {k: dict(v) for k, v in bucket["by_model"].items()},
        }


class FlowScope:
    """Context manager that tags any `record(...)` calls made on this
    thread with a particular flow label, so call-sites that don't know
    the flow (deep inside provider code) can still attribute properly.
    """
    def __init__(self, flow: str):
        self.flow = flow
        self._prev = None

    def __enter__(self):
        self._prev = getattr(_current, "flow", None)
        _current.flow = self.flow
        return self

    def __exit__(self, exc_type, exc, tb):
        _current.flow = self._prev


def get_current_flow() -> str:
    return getattr(_current, "flow", None) or "other"
