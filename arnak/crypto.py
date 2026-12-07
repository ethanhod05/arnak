"""Ed25519-signed delegation capability tokens.

Token format:  base64url(payload_json) + "." + base64url(signature)

Payload fields:
    jti        unique delegation id (uuid4 hex)
    iss        sender id (vault owner whose key gets injected)
    sub        recipient id
    provider   "openai" | "anthropic"
    models     list[str] — empty means all models allowed
    unit_cap   max Arnak Units (1 Unit = 1,000 provider tokens)
    iat / exp  unix timestamps

v0.1 uses a single registry signing key. Roadmap: per-sender keys, then
AP2-compatible Verifiable Credential mandates (see STRATEGY.md).
"""

from __future__ import annotations

import base64
import json
import time
import uuid

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)


class TokenError(Exception):
    """Invalid, malformed, or expired delegation token."""


def _b64e(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _b64d(data: str) -> bytes:
    return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))


def generate_keypair() -> tuple[bytes, bytes]:
    """Return (private_pem, public_pem)."""
    priv = Ed25519PrivateKey.generate()
    priv_pem = priv.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    pub_pem = priv.public_key().public_bytes(
        serialization.Encoding.PEM,
        serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    return priv_pem, pub_pem


def load_private_key(pem: bytes) -> Ed25519PrivateKey:
    return serialization.load_pem_private_key(pem, password=None)


def load_public_key(pem: bytes) -> Ed25519PublicKey:
    return serialization.load_pem_public_key(pem)


def issue_delegation(
    private_key: Ed25519PrivateKey,
    *,
    sender: str,
    recipient: str,
    provider: str,
    unit_cap: float,
    ttl_seconds: int,
    models: list[str] | None = None,
) -> tuple[str, dict]:
    """Sign a new delegation. Returns (token, payload)."""
    if provider not in ("openai", "anthropic"):
        raise ValueError(f"unsupported provider: {provider}")
    if unit_cap <= 0:
        raise ValueError("unit_cap must be positive")
    now = int(time.time())
    payload = {
        "jti": uuid.uuid4().hex,
        "iss": sender,
        "sub": recipient,
        "provider": provider,
        "models": models or [],
        "unit_cap": unit_cap,
        "iat": now,
        "exp": now + ttl_seconds,
    }
    body = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode()
    token = f"{_b64e(body)}.{_b64e(private_key.sign(body))}"
    return token, payload


def verify_delegation(token: str, public_key: Ed25519PublicKey) -> dict:
    """Verify signature and expiry. Returns the payload or raises TokenError."""
    try:
        body_b64, sig_b64 = token.strip().split(".")
        body, sig = _b64d(body_b64), _b64d(sig_b64)
    except (ValueError, TypeError) as exc:
        raise TokenError("malformed token") from exc
    try:
        public_key.verify(sig, body)
    except InvalidSignature as exc:
        raise TokenError("invalid signature") from exc
    payload = json.loads(body)
    if payload.get("exp", 0) < time.time():
        raise TokenError("delegation expired")
    return payload
