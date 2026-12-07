"""Arnak Exchange Router.

Implements the Dynamic Conversion Equation:

    C_ark = ((T_in * P_in) + (T_out * P_out)) * R_market * (1 + mu)

Where:
    T_in / T_out    — token counts from the upstream response
    P_in / P_out    — provider retail price per token (USD), from PROVIDER_PRICES
    R_market        — admin-configured ARK/USD peg (default: 1 USD = 1000 ARK)
    mu              — liquidity spread fee (platform + optional LP routing premium)

The router is intentionally DB-free: it receives an ExchangeRate snapshot as a
plain dataclass so it can be called from the proxy mid-request without a DB
round-trip. The proxy fetches the live rate once at startup (or on a TTL) and
passes it in.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal, ROUND_UP
from typing import Literal

# ── Provider price matrix ──────────────────────────────────────────────────────
# USD per token. Source: public pricing pages as of June 2026.
# Key format: "<provider>/<model>"
# Add new models here; the router falls back to the provider default if the
# exact model string isn't found.

ProviderKey = str  # e.g. "openai/gpt-4o"

PROVIDER_PRICES: dict[ProviderKey, tuple[float, float]] = {
    # (price_per_input_token_usd, price_per_output_token_usd)

    # ── OpenAI ────────────────────────────────────────────────────────────────
    "openai/gpt-4o":           (2.50e-6,  10.00e-6),
    "openai/gpt-4o-mini":      (0.15e-6,   0.60e-6),
    "openai/gpt-5":            (5.00e-6,  20.00e-6),   # estimated
    "openai/o3":               (10.00e-6, 40.00e-6),
    "openai/o4-mini":          (1.10e-6,   4.40e-6),
    # provider-level fallback
    "openai/*":                (2.50e-6,  10.00e-6),

    # ── Anthropic ─────────────────────────────────────────────────────────────
    "anthropic/claude-sonnet-4-6":       (3.00e-6,  15.00e-6),
    "anthropic/claude-opus-4-8":         (15.00e-6, 75.00e-6),
    "anthropic/claude-haiku-4-5":        (0.80e-6,   4.00e-6),
    # provider-level fallback
    "anthropic/*":             (3.00e-6,  15.00e-6),
}

DEFAULT_ARK_PER_USD: int = 1_000   # 1 USD = 1,000 ARK (baseline peg)
DEFAULT_SPREAD_FEE: float = 0.02   # 2% platform fee


# ── Data types ────────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class ExchangeRate:
    """Snapshot of the active rate config. Fetched from exchange_rates table."""
    ark_per_usd: Decimal
    spread_fee:  Decimal           # platform mu

    @classmethod
    def default(cls) -> "ExchangeRate":
        return cls(
            ark_per_usd=Decimal(DEFAULT_ARK_PER_USD),
            spread_fee=Decimal(str(DEFAULT_SPREAD_FEE)),
        )


@dataclass(frozen=True)
class ProviderPrices:
    price_in_usd:  Decimal   # P_in
    price_out_usd: Decimal   # P_out


@dataclass(frozen=True)
class ConversionResult:
    ark_cost:      Decimal        # C_ark — total ARK to debit
    usd_cost:      Decimal        # raw USD cost before ARK conversion
    price_in_usd:  Decimal        # P_in snapshot (stored in inference_logs)
    price_out_usd: Decimal        # P_out snapshot
    market_rate:   Decimal        # R_market snapshot
    effective_mu:  Decimal        # platform spread + LP premium
    lp_user_id:    str | None     # set if routed through a liquidity provider


@dataclass
class LiquidityProvider:
    user_id:         str
    provider_name:   str
    routing_premium: Decimal


# ── Price lookup ──────────────────────────────────────────────────────────────

def get_provider_prices(provider: str, model: str) -> ProviderPrices:
    """Return (P_in, P_out) for a provider/model pair.

    Falls back to the provider wildcard entry if the exact model isn't listed.
    Raises ValueError if the provider itself is unknown.
    """
    exact_key = f"{provider}/{model}"
    wildcard  = f"{provider}/*"

    if exact_key in PROVIDER_PRICES:
        p_in, p_out = PROVIDER_PRICES[exact_key]
    elif wildcard in PROVIDER_PRICES:
        p_in, p_out = PROVIDER_PRICES[wildcard]
    else:
        known = {k.split("/")[0] for k in PROVIDER_PRICES}
        raise ValueError(
            f"unknown provider {provider!r}. Known providers: {sorted(known)}"
        )

    return ProviderPrices(
        price_in_usd=Decimal(str(p_in)),
        price_out_usd=Decimal(str(p_out)),
    )


# ── Conversion equation ───────────────────────────────────────────────────────

def compute_ark_cost(
    *,
    tokens_in:  int,
    tokens_out: int,
    provider:   str,
    model:      str,
    rate:       ExchangeRate,
    lp:         LiquidityProvider | None = None,
) -> ConversionResult:
    """Compute C_ark = ((T_in*P_in) + (T_out*P_out)) * R_market * (1 + mu).

    If a LiquidityProvider is supplied (cross-provider routing), their premium
    is added to the platform spread fee: effective_mu = spread_fee + lp.routing_premium.

    Returns a ConversionResult with all audit-snapshot fields populated.
    """
    prices = get_provider_prices(provider, model)

    usd_cost = (
        Decimal(tokens_in)  * prices.price_in_usd +
        Decimal(tokens_out) * prices.price_out_usd
    )

    effective_mu = rate.spread_fee
    lp_user_id   = None
    if lp is not None:
        effective_mu = effective_mu + lp.routing_premium
        lp_user_id   = lp.user_id

    ark_cost = usd_cost * rate.ark_per_usd * (Decimal("1") + effective_mu)
    # Round up to 6 decimal places — always favour the platform over the user
    ark_cost = ark_cost.quantize(Decimal("0.000001"), rounding=ROUND_UP)

    return ConversionResult(
        ark_cost=ark_cost,
        usd_cost=usd_cost,
        price_in_usd=prices.price_in_usd,
        price_out_usd=prices.price_out_usd,
        market_rate=rate.ark_per_usd,
        effective_mu=effective_mu,
        lp_user_id=lp_user_id,
    )


# ── Liquidity router ─────────────────────────────────────────────────────────

class InsufficientLiquidity(Exception):
    """No liquidity provider available for the requested provider."""


class LiquidityRouter:
    """Selects the cheapest available LP for a provider the requester lacks.

    In production this queries the liquidity_providers table. This in-memory
    implementation is used for tests and the local demo.
    """

    def __init__(self, providers: list[LiquidityProvider] | None = None):
        self._providers: list[LiquidityProvider] = providers or []

    def register(self, lp: LiquidityProvider) -> None:
        self._providers.append(lp)

    def find(self, provider: str, exclude_user_id: str) -> LiquidityProvider:
        """Return the LP with the lowest premium for `provider`.

        Excludes the requesting user (they're the one who needs the route).
        Raises InsufficientLiquidity if nobody is available.
        """
        candidates = [
            lp for lp in self._providers
            if lp.provider_name == provider and lp.user_id != exclude_user_id
        ]
        if not candidates:
            raise InsufficientLiquidity(
                f"no liquidity provider available for {provider!r}"
            )
        return min(candidates, key=lambda lp: lp.routing_premium)
