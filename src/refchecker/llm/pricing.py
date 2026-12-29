"""List prices of the models, in one place.

USD per million tokens ``(input, output)``, standard tier, short prompts,
as read on 2026-12-28 from the providers' own pages:

* https://platform.claude.com/docs/en/about-claude/pricing
* https://developers.openai.com/api/docs/pricing
* https://aistudio.google.com/docs/pricing

A model that is not listed has no known price. It is never given the price of
a model with a similar name. Cached input is counted at the full input price
and web-search fees are not included, so a shown cost is an estimate.
"""

from __future__ import annotations

import re
from datetime import date
from typing import Dict, NamedTuple, Optional, Tuple

Rates = Tuple[float, float]


class _Tier(NamedTuple):
    """Higher price for requests with more than ``above`` prompt tokens."""

    above: int
    rates: Rates


PRICES: Dict[str, Rates] = {
    # Anthropic
    'claude-fable-5-2': (8.0, 40.0),
    'claude-mythos-5-2': (8.0, 40.0),
    'claude-fable-5-1': (10.0, 50.0),
    'claude-mythos-5-1': (10.0, 50.0),
    'claude-fable-5': (10.0, 50.0),
    'claude-mythos-5': (10.0, 50.0),
    'claude-opus-5-6': (4.0, 20.0),
    'claude-opus-5-5': (4.0, 20.0),
    'claude-opus-5': (5.0, 25.0),
    'claude-opus-4-8': (5.0, 25.0),
    'claude-opus-4-7': (5.0, 25.0),
    'claude-opus-4-6': (5.0, 25.0),
    'claude-opus-4-5': (5.0, 25.0),
    'claude-opus-4-1': (15.0, 75.0),
    'claude-opus-4': (15.0, 75.0),
    'claude-sonnet-5-6': (2.0, 10.0),
    'claude-sonnet-5-5': (2.0, 10.0),
    'claude-sonnet-5': (2.0, 10.0),
    'claude-sonnet-4-6': (3.0, 15.0),
    'claude-sonnet-4-5': (3.0, 15.0),
    'claude-sonnet-4': (3.0, 15.0),
    'claude-haiku-5-5': (0.10, 0.50),
    'claude-haiku-4-5': (1.0, 5.0),
    # OpenAI
    'gpt-6.3-astra': (8.0, 40.0),
    'gpt-6.2-astra': (8.0, 40.0),
    'gpt-6.2-sol': (2.0, 10.0),
    'gpt-6.1-sol': (2.0, 10.0),
    'gpt-6.1-terra': (1.0, 5.0),
    'gpt-6-astra': (10.0, 50.0),
    'gpt-6-sol': (2.0, 10.0),
    'gpt-6-luna': (0.10, 0.50),
    'gpt-5.6-sol': (5.0, 30.0),
    'gpt-5.6-terra': (2.0, 12.0),
    'gpt-5.6-luna': (0.20, 1.20),
    'gpt-5.5': (5.0, 30.0),
    'gpt-5.5-pro': (30.0, 180.0),
    'gpt-5.4': (2.50, 15.0),
    'gpt-5.4-pro': (30.0, 180.0),
    'gpt-5.4-mini': (0.75, 4.50),
    'gpt-5.4-nano': (0.20, 1.25),
    'gpt-5.2': (1.75, 14.0),
    'gpt-5.2-pro': (21.0, 168.0),
    'gpt-5.1': (1.25, 10.0),
    'gpt-4.1': (2.0, 8.0),
    'gpt-4.1-mini': (0.40, 1.60),
    'gpt-4o': (2.50, 10.0),
    'gpt-4o-mini': (0.15, 0.60),
    # Google
    'gemini-4-carbon': (4.0, 20.0),
    'gemini-4-neon': (3.0, 15.0),
    'gemini-4-hydrogen': (1.50, 7.50),
    'gemini-3.8-flash': (1.50, 7.50),
    'gemini-3.6-flash': (1.50, 7.50),
    'gemini-3.5-flash-lite': (0.30, 2.50),
    'gemini-3.1-flash-lite': (0.25, 1.50),
    'gemini-3.1-pro-preview': (2.0, 12.0),
    'gemini-3-flash-preview': (0.50, 3.0),
    'gemini-2.5-flash-lite': (0.10, 0.40),
}

#: Price until and including a date, when the provider announced a change.
UNTIL: Dict[str, Tuple[date, Rates]] = {
    'gemini-3.8-flash': (date(2026, 12, 31), (0.75, 3.75)),
    'gemini-3.6-flash': (date(2026, 12, 31), (0.75, 3.75)),
}

#: Only tiers whose exact threshold the price page states.
LONG_PROMPTS: Dict[str, _Tier] = {
    'claude-haiku-5-5': _Tier(100_000, (0.50, 2.50)),
    'gemini-3.1-pro-preview': _Tier(200_000, (4.0, 18.0)),
}

# A reseller's prefix ("bedrock/...") is kept: its price is not the provider's own.
_PREFIX = re.compile(r'^(?:openai|anthropic|gemini|google|models)/')
_SNAPSHOT = re.compile(r'[-@](?:\d{8}|\d{4}-\d{2}-\d{2}|latest)$')


def listed_model(model: Optional[str]) -> Optional[str]:
    """The table's name for *model*, or None. Accepts dated snapshots and ``provider/`` prefixes."""
    name = (model or '').strip().lower()
    name = _SNAPSHOT.sub('', _PREFIX.sub('', name))
    return name if name in PRICES else None


def listed_price(model: Optional[str], *, prompt_tokens: int = 0, on: Optional[date] = None) -> Optional[Rates]:
    """``(input, output)`` USD per million tokens, or None when the price is not known."""
    name = listed_model(model)
    if name is None:
        return None
    tier = LONG_PROMPTS.get(name)
    if tier and prompt_tokens > tier.above:
        return tier.rates
    until = UNTIL.get(name)
    if until and (on or date.today()) <= until[0]:
        return until[1]
    return PRICES[name]


def estimate_cost_usd(model: Optional[str], input_tokens: int, output_tokens: int) -> Optional[float]:
    """Cost of one call at list price, or None when the price is not known."""
    rates = listed_price(model, prompt_tokens=input_tokens)
    if rates is None:
        return None
    return (input_tokens * rates[0] + output_tokens * rates[1]) / 1_000_000
