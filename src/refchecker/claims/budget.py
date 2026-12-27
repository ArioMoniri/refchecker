"""Limits on calls, tokens and spend, and what a run has used.

Token counts come from the provider's responses through the shared usage
tracker. A call whose usage was not reported makes the total "unknown"; it is
never counted as zero.
"""

from __future__ import annotations

import re
import threading
from typing import Any, Dict, Optional

from refchecker.llm import usage_tracker

FLOW = 'claims'


class BudgetReached(Exception):
    """A limit would be passed by the next call."""

    def __init__(self, limit: str):
        super().__init__(limit)
        self.limit = limit


def price_basis(provider: Optional[str], model: Optional[str]) -> str:
    """``provider``, ``table`` or ``unknown``: how the cost of this model is known.

    The usage meter falls back to a flat rate for models it has no price for.
    That is not good enough to enforce a spending limit, so a price counts only
    when the table names this model and not merely its family.
    """
    name = (model or '').lower()
    if (provider or '').lower() == 'litellm':
        try:
            from refchecker.llm.providers import import_litellm
            prices = import_litellm().model_cost
            entry = prices.get(model) or prices.get((model or '').split('/', 1)[-1])
            if entry and entry.get('input_cost_per_token') is not None:
                return 'provider'
        except Exception:  # noqa: BLE001 - LiteLLM is optional
            pass
        return 'unknown'
    if (provider or '').lower() in ('vllm', 'azure', 'chatgpt'):
        return 'unknown'    # a local server, a deployment name, a subscription
    for key, _rates in usage_tracker._PRICES_BY_LENGTH:
        if key == 'gemini':
            continue
        # "gpt-5" must not price "gpt-5.2", nor "claude-opus-4" price "claude-opus-4-6".
        if re.search(r'(?:^|[/:])%s(?![.\d])(?!-\d{1,2}(?!\d))(?!-(?:mini|nano|lite|pro|flash)\b)' % re.escape(key), name):
            return 'table'
    return 'unknown'


class Budget:
    """Reserve before a call, settle after it. Thread-safe."""

    def __init__(self, tracker_id: str, *, max_calls: Optional[int] = None, max_tokens: Optional[int] = None,
                 max_usd: Optional[float] = None, basis: str = 'unknown', model: Optional[str] = None):
        self.tracker_id = tracker_id
        self.max_calls, self.max_tokens, self.max_usd = max_calls, max_tokens, max_usd
        self.basis, self._model = basis, model
        self._start = self._flow()
        self._lock = threading.Lock()
        self._calls = 0
        self._reserved = 0

    def _flow(self) -> Dict[str, Any]:
        return usage_tracker.snapshot(self.tracker_id)['by_flow'].get(
            FLOW, {'input_tokens': 0, 'output_tokens': 0, 'cost_usd': 0.0, 'calls': 0})

    def _used(self) -> Dict[str, Any]:
        now, start = self._flow(), self._start
        cost = None
        if now['cost_usd'] is not None and start['cost_usd'] is not None:
            cost = now['cost_usd'] - start['cost_usd']
        return {'input_tokens': now['input_tokens'] - start['input_tokens'],
                'output_tokens': now['output_tokens'] - start['output_tokens'],
                'calls': now['calls'] - start['calls'], 'cost_usd': cost}

    def reserve(self, prompt_chars: int, output_tokens: int) -> int:
        """Claim room for one call. Raises :class:`BudgetReached`."""
        estimate = prompt_chars // 4 + output_tokens
        with self._lock:
            used = self._used()
            if self.max_calls is not None and self._calls >= self.max_calls:
                raise BudgetReached('calls')
            tokens = used['input_tokens'] + used['output_tokens'] + self._reserved
            if self.max_tokens is not None and tokens + estimate > self.max_tokens:
                raise BudgetReached('tokens')
            if self.max_usd is not None:
                pending = usage_tracker.estimate_cost_usd(self._model, prompt_chars // 4, output_tokens) or 0.0
                if used['cost_usd'] is None or used['cost_usd'] + pending > self.max_usd:
                    raise BudgetReached('cost')
            self._calls += 1
            self._reserved += estimate
        return estimate

    def settle(self, estimate: int) -> None:
        with self._lock:
            self._reserved = max(0, self._reserved - estimate)

    def usage(self) -> Dict[str, Any]:
        """Usage so far; None means "unknown"."""
        used = self._used()
        with self._lock:
            calls = self._calls
        reported = used['calls'] >= calls
        cost = used['cost_usd'] if self.basis != 'unknown' and reported else None
        return {
            'calls': calls,
            'input_tokens': used['input_tokens'] if reported else None,
            'output_tokens': used['output_tokens'] if reported else None,
            'cost_usd': round(cost, 6) if cost is not None else None,
            'price_basis': self.basis,
        }
