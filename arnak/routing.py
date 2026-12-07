"""Arnak dual-routing compliance layer.

Two routing modes are enforced at the proxy boundary:

  PRIVATE_IAM  — request carries an X-ARNAK-DELEGATION-SIG token.
                 The sender explicitly delegated capacity from their own
                 provider vault. The proxy injects the sender's key and
                 routes to the named proprietary provider (OpenAI, Anthropic).
                 This is IAM software: the sender controls their own asset.

  PUBLIC_MARKET — request carries X-ARNAK-WALLET-ID / X-ARNAK-WALLET-SIG.
                  The caller is burning generic open-market $ARK$ tokens with
                  no link to a proprietary API key. The proxy MUST:
                    (a) reject any proprietary model (OpenAI, Anthropic, etc.)
                    (b) select an open-weights liquidity provider node and
                        route through their self-hosted endpoint.

This segregation means Arnak cannot be characterised as reselling proprietary
API access — public ARK holders never touch a closed model.
"""

from __future__ import annotations

from enum import Enum


class RoutingMode(Enum):
    PRIVATE_IAM   = "private_iam"
    PUBLIC_MARKET = "public_market"


# ── Open-weights model allowlist ──────────────────────────────────────────────
# Public-market requests may only name models on this list.
# Prefixes are checked so "meta-llama/Llama-4-Scout-17B-16E-Instruct" matches
# the prefix "meta-llama/".

OPEN_WEIGHTS_PREFIXES: tuple[str, ...] = (
    "meta-llama/",
    "deepseek/",
    "mistralai/",
    "google/gemma",
    "microsoft/phi",
    "qwen/",
    "01-ai/",
    "tiiuae/falcon",
    "bigcode/starcoder",
    "codellama/",
)

OPEN_WEIGHTS_EXACT: frozenset[str] = frozenset({
    "llama-4-scout",
    "llama-4-maverick",
    "deepseek-v3",
    "deepseek-r1",
    "deepseek-r1-distill-llama-70b",
    "mistral-7b-instruct",
    "gemma-3-27b-it",
    "phi-4",
    "qwen2.5-72b-instruct",
})

# Proprietary providers that public-market tokens must never reach
PROPRIETARY_PROVIDERS: frozenset[str] = frozenset({"openai", "anthropic"})


def is_open_weights(model: str) -> bool:
    """Return True if model is on the open-weights allowlist."""
    m = model.lower()
    if m in OPEN_WEIGHTS_EXACT:
        return True
    return any(m.startswith(p) for p in OPEN_WEIGHTS_PREFIXES)


def classify_request(headers: dict[str, str]) -> RoutingMode:
    """Determine routing mode from request headers.

    Headers are lowercased by FastAPI before we receive them.
    Raises ValueError if neither auth scheme is present.
    """
    if "x-arnak-delegation-sig" in headers:
        return RoutingMode.PRIVATE_IAM
    if "x-arnak-wallet-id" in headers:
        return RoutingMode.PUBLIC_MARKET
    raise ValueError(
        "request must carry either X-ARNAK-DELEGATION-SIG (private IAM) "
        "or X-ARNAK-WALLET-ID (public market)"
    )
