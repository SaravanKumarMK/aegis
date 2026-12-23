"""Per-client-IP token bucket, per instance, with a bounded map.

The map is an LRU capped at ``max_clients``: an attacker rotating addresses
evicts old buckets instead of growing memory. The daily caps in Postgres are
what bound cost; this only smooths bursts.
"""

from __future__ import annotations

from collections import OrderedDict

from aegis.core.clock import SYSTEM_CLOCK, Clock


class TokenBucketLimiter:
    def __init__(
        self,
        *,
        capacity: float = 120.0,
        refill_per_s: float = 4.0,
        max_clients: int = 10_000,
        clock: Clock = SYSTEM_CLOCK,
    ) -> None:
        self.capacity = capacity
        self.refill = refill_per_s
        self.max_clients = max_clients
        self._clock = clock
        self._buckets: OrderedDict[str, tuple[float, float]] = OrderedDict()

    def __len__(self) -> int:
        return len(self._buckets)

    def allow(self, key: str, cost: float = 1.0) -> bool:
        now = self._clock.monotonic()
        tokens, last = self._buckets.pop(key, (self.capacity, now))
        tokens = min(self.capacity, tokens + (now - last) * self.refill)
        ok = tokens >= cost
        if ok:
            tokens -= cost
        self._buckets[key] = (tokens, now)
        while len(self._buckets) > self.max_clients:
            self._buckets.popitem(last=False)
        return ok
