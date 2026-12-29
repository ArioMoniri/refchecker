"""Cost of a run, or an honest "not known"."""

from __future__ import annotations

from typing import Optional

from refchecker.llm.pricing import estimate_cost_usd, listed_price  # noqa: F401 - listed_price is used through this module


def call_cost(model: str, input_tokens: Optional[int], output_tokens: Optional[int], reported: Optional[float]) -> Optional[float]:
    """Cost of one call: what the provider library reported, else the listed price, else None."""
    if reported is not None:
        return reported
    if input_tokens is None or output_tokens is None:
        return None
    return estimate_cost_usd(model, input_tokens, output_tokens)
