"""One price table for the badge, the totals page, claim checks and curation."""

from datetime import date

import pytest

from backend import usage_tracker as totals
from refchecker.claims.budget import price_basis
from refchecker.config.settings import CURATED_FALLBACK_MODELS, DEFAULT_EXTRACTION_MODELS, DEFAULT_HALLUCINATION_MODELS
from refchecker.curation.pricing import call_cost
from refchecker.llm.pricing import estimate_cost_usd, listed_price

PRICED = ('openai', 'anthropic', 'google')


def test_every_offered_model_of_a_priced_provider_has_a_price():
    offered = [(p, m) for p in PRICED for m in [*CURATED_FALLBACK_MODELS[p], DEFAULT_EXTRACTION_MODELS[p], DEFAULT_HALLUCINATION_MODELS[p]]]
    assert [m for p, m in offered if listed_price(m) is None or price_basis(p, m) != 'table'] == []


@pytest.mark.parametrize('model', ['gpt-5.7-example', 'gpt-4o-mini-example', 'gemini-9-example', 'local-model', '', None, 'api:assetfeed', 'bedrock/claude-opus-4-6'])
def test_a_model_without_a_listed_price_has_an_unknown_cost(model):
    assert estimate_cost_usd(model, 1000, 1000) is None


def test_snapshots_and_provider_prefixes_use_the_models_own_price():
    assert listed_price('gpt-4o-2024-08-06') == listed_price('openai/gpt-4o') == listed_price('gpt-4o')
    assert listed_price('anthropic/claude-sonnet-4-5-20250929') == listed_price('claude-sonnet-4-5')
    assert listed_price('gpt-4o') != listed_price('gpt-4o-mini')


def test_long_prompts_and_dated_prices():
    assert listed_price('claude-haiku-5-5', prompt_tokens=100_000) == (0.10, 0.50)
    assert listed_price('claude-haiku-5-5', prompt_tokens=100_001) == (0.50, 2.50)
    assert listed_price('gemini-3.6-flash', on=date(2026, 12, 31)) == (0.75, 3.75)
    assert listed_price('gemini-3.6-flash', on=date(2027, 1, 1)) == (1.50, 7.50)


def test_every_view_of_one_call_shows_the_same_cost(monkeypatch):
    monkeypatch.setattr(totals, '_TOTALS', {})
    totals.record_usage('anthropic', 'claude-opus-4-6', 1_000_000, 1_000_000)
    assert totals.get_usage_totals()['totals']['cost_usd'] == pytest.approx(30.0)
    assert estimate_cost_usd('claude-opus-4-6', 1_000_000, 1_000_000) == call_cost('claude-opus-4-6', 1_000_000, 1_000_000, None) == pytest.approx(30.0)


def test_a_deployment_name_is_not_priced(monkeypatch):
    monkeypatch.setattr(totals, '_TOTALS', {})
    totals.record_usage('azure', 'gpt-4o', 10, 10)
    assert totals.get_usage_totals()['totals']['cost_usd'] is None
