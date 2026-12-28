"""Cost of a run, or an honest "not known"."""

from __future__ import annotations

import re
from typing import Optional

from refchecker.llm.usage_tracker import _PRICES_PER_MILLION

_FALLBACK_KEYS = frozenset({'gemini'})


def listed_price(model: str) -> Optional[tuple]:
    """``(input, output)`` USD per million tokens when the app lists this exact model.

    Family prefixes do not count: a newer model with a similar name has its
    own price, and showing the older one would be a made-up figure.
    """
    name = re.sub(r'-(?:\d{8}|\d{4}-\d{2}-\d{2}|latest)$', '', (model or '').lower().strip())
    return next((rates for key, rates in _PRICES_PER_MILLION if key == name and key not in _FALLBACK_KEYS), None)


def call_cost(model: str, input_tokens: Optional[int], output_tokens: Optional[int], reported: Optional[float]) -> Optional[float]:
    """Cost of one call: what the provider library reported, else the listed price, else None."""
    if reported is not None:
        return reported
    rates = listed_price(model)
    if rates is None or input_tokens is None or output_tokens is None:
        return None
    return (input_tokens * rates[0] + output_tokens * rates[1]) / 1_000_000
