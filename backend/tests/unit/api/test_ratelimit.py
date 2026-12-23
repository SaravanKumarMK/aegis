from __future__ import annotations

from aegis.api.ratelimit import TokenBucketLimiter
from aegis.core.clock import FrozenClock


def test_bucket_refuses_bursts_then_refills() -> None:
    clock = FrozenClock()
    lim = TokenBucketLimiter(capacity=3, refill_per_s=1, clock=clock)
    assert [lim.allow("a") for _ in range(4)] == [True, True, True, False]
    clock.advance(1)
    assert lim.allow("a") and not lim.allow("a")
    assert lim.allow("b")  # buckets are per client


def test_rate_limiter_memory_is_bounded() -> None:
    lim = TokenBucketLimiter(capacity=1, refill_per_s=0, max_clients=100, clock=FrozenClock())
    for i in range(10_000):
        lim.allow(f"10.0.{i // 256}.{i % 256}")
    assert len(lim) == 100


def test_eviction_is_least_recently_seen() -> None:
    lim = TokenBucketLimiter(capacity=1, refill_per_s=0, max_clients=2, clock=FrozenClock())
    lim.allow("a")
    lim.allow("b")
    lim.allow("a")  # refresh a
    lim.allow("c")  # evicts b
    assert not lim.allow("a")  # a's spent bucket survived
