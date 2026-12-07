"""In-memory idempotency cache for the /transfer endpoint.

Stores (response_body, timestamp) by idempotency key. Duplicate requests
within the TTL window return the cached response without touching the ledger.

Thread-safe for asyncio use (single event loop, no shared mutable state across
coroutines without an await boundary). Pruning runs inline on every write so
memory stays bounded without a background task.
"""

from __future__ import annotations

import time
from typing import Any, Callable


class IdempotencyCache:
    def __init__(
        self,
        ttl_seconds: int = 120,
        clock: Callable[[], float] = time.monotonic,
    ):
        self._ttl   = ttl_seconds
        self._clock = clock
        self._store: dict[str, tuple[float, Any]] = {}  # key → (ts, body)

    def _prune(self) -> None:
        cutoff = self._clock() - self._ttl
        stale = [k for k, (ts, _) in self._store.items() if ts < cutoff]
        for k in stale:
            del self._store[k]

    def get(self, key: str) -> Any | None:
        """Return cached response body if key is still live, else None."""
        entry = self._store.get(key)
        if entry is None:
            return None
        ts, body = entry
        if self._clock() - ts >= self._ttl:
            del self._store[key]
            return None
        return body

    def set(self, key: str, body: Any) -> None:
        """Cache a response body under key. Prunes expired entries."""
        self._prune()
        self._store[key] = (self._clock(), body)

    def __len__(self) -> int:
        return len(self._store)

    def __bool__(self) -> bool:
        return True   # an empty cache is still a valid cache
