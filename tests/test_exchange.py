"""Tests for the Arnak exchange router and liquidity system."""

from decimal import Decimal

import pytest

from arnak.exchange import (
    DEFAULT_ARK_PER_USD,
    DEFAULT_SPREAD_FEE,
    ExchangeRate,
    InsufficientLiquidity,
    LiquidityProvider,
    LiquidityRouter,
    compute_ark_cost,
    get_provider_prices,
)

RATE = ExchangeRate.default()   # 1 USD = 1000 ARK, mu = 0.02


# ── Price lookup ──────────────────────────────────────────────────────────────

def test_exact_model_lookup():
    p = get_provider_prices("openai", "gpt-4o")
    assert p.price_in_usd  == Decimal("0.0000025")
    assert p.price_out_usd == Decimal("0.00001")


def test_wildcard_fallback():
    # "openai/unknown-future-model" should fall back to openai/*
    p_unknown  = get_provider_prices("openai", "unknown-future-model")
    p_wildcard = get_provider_prices("openai", "*")
    assert p_unknown == p_wildcard


def test_unknown_provider_raises():
    with pytest.raises(ValueError, match="unknown provider"):
        get_provider_prices("cohere", "command-r")


# ── Conversion equation ───────────────────────────────────────────────────────

def test_openai_gpt4o_conversion():
    # 600 in + 400 out on gpt-4o at default rate
    # USD cost = (600 * 2.5e-6) + (400 * 10e-6) = 0.0015 + 0.004 = 0.0055
    # ARK cost = 0.0055 * 1000 * 1.02 = 5.61
    result = compute_ark_cost(
        tokens_in=600, tokens_out=400,
        provider="openai", model="gpt-4o",
        rate=RATE,
    )
    assert result.usd_cost  == Decimal("0.0055")
    assert result.ark_cost  == Decimal("5.610000")
    assert result.market_rate  == Decimal("1000")
    assert result.effective_mu == Decimal("0.02")
    assert result.lp_user_id is None


def test_anthropic_sonnet_conversion():
    # 600 in + 400 out on claude-sonnet-4-6
    # USD = (600 * 3e-6) + (400 * 15e-6) = 0.0018 + 0.006 = 0.0078
    # ARK = 0.0078 * 1000 * 1.02 = 7.956 → rounds up to 7.956000
    result = compute_ark_cost(
        tokens_in=600, tokens_out=400,
        provider="anthropic", model="claude-sonnet-4-6",
        rate=RATE,
    )
    assert result.usd_cost == Decimal("0.0078")
    assert result.ark_cost == Decimal("7.956000")


def test_zero_tokens_zero_cost():
    result = compute_ark_cost(
        tokens_in=0, tokens_out=0,
        provider="openai", model="gpt-4o-mini",
        rate=RATE,
    )
    assert result.ark_cost == Decimal("0.000000")


def test_custom_rate_and_spread():
    rate = ExchangeRate(ark_per_usd=Decimal("500"), spread_fee=Decimal("0.05"))
    result = compute_ark_cost(
        tokens_in=1000, tokens_out=1000,
        provider="openai", model="gpt-4o",
        rate=rate,
    )
    # USD = (1000 * 2.5e-6) + (1000 * 10e-6) = 0.0025 + 0.01 = 0.0125
    # ARK = 0.0125 * 500 * 1.05 = 6.5625
    assert result.ark_cost == Decimal("6.562500")
    assert result.market_rate == Decimal("500")
    assert result.effective_mu == Decimal("0.05")


def test_ark_cost_rounds_up():
    # Ensure we never under-charge due to rounding
    rate = ExchangeRate(ark_per_usd=Decimal("1000"), spread_fee=Decimal("0.02"))
    result = compute_ark_cost(
        tokens_in=1, tokens_out=1,
        provider="anthropic", model="claude-haiku-4-5",
        rate=rate,
    )
    # USD = (1 * 8e-7) + (1 * 4e-6) = 0.0000048
    # ARK = 0.0000048 * 1000 * 1.02 = 0.004896
    assert result.ark_cost == Decimal("0.004896")


# ── Liquidity router — direct provider (no LP needed) ─────────────────────────

def test_lp_routing_adds_premium():
    lp = LiquidityProvider(
        user_id="alice", provider_name="anthropic", routing_premium=Decimal("0.005")
    )
    result = compute_ark_cost(
        tokens_in=600, tokens_out=400,
        provider="anthropic", model="claude-sonnet-4-6",
        rate=RATE,
        lp=lp,
    )
    # effective mu = 0.02 + 0.005 = 0.025
    # ARK = 0.0078 * 1000 * 1.025 = 7.995
    assert result.effective_mu == Decimal("0.025")
    assert result.ark_cost     == Decimal("7.995000")
    assert result.lp_user_id   == "alice"


def test_lp_cost_higher_than_direct():
    base = compute_ark_cost(
        tokens_in=600, tokens_out=400,
        provider="anthropic", model="claude-sonnet-4-6",
        rate=RATE,
    )
    lp = LiquidityProvider(
        user_id="alice", provider_name="anthropic", routing_premium=Decimal("0.01")
    )
    routed = compute_ark_cost(
        tokens_in=600, tokens_out=400,
        provider="anthropic", model="claude-sonnet-4-6",
        rate=RATE,
        lp=lp,
    )
    assert routed.ark_cost > base.ark_cost


# ── LiquidityRouter selection ─────────────────────────────────────────────────

def test_router_picks_cheapest_lp():
    router = LiquidityRouter([
        LiquidityProvider("alice", "anthropic", Decimal("0.01")),
        LiquidityProvider("bob",   "anthropic", Decimal("0.005")),  # cheaper
        LiquidityProvider("carol", "openai",    Decimal("0.003")),  # wrong provider
    ])
    lp = router.find("anthropic", exclude_user_id="user-b")
    assert lp.user_id == "bob"


def test_router_excludes_requester():
    router = LiquidityRouter([
        LiquidityProvider("alice", "anthropic", Decimal("0.01")),
    ])
    # alice is the one requesting — she shouldn't route through herself
    with pytest.raises(InsufficientLiquidity):
        router.find("anthropic", exclude_user_id="alice")


def test_router_no_providers_raises():
    router = LiquidityRouter()
    with pytest.raises(InsufficientLiquidity):
        router.find("anthropic", exclude_user_id="anyone")


def test_router_wrong_provider_raises():
    router = LiquidityRouter([
        LiquidityProvider("alice", "openai", Decimal("0.01")),
    ])
    with pytest.raises(InsufficientLiquidity):
        router.find("anthropic", exclude_user_id="bob")
