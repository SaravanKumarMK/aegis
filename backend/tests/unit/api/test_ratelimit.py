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


def _req(xff: str | None, peer: str = "10.9.9.9") -> object:
    from starlette.requests import Request

    headers = [(b"x-forwarded-for", xff.encode())] if xff is not None else []
    return Request({"type": "http", "headers": headers, "client": (peer, 1234)})


def test_client_ip_ignores_forwarded_for_unless_hops_are_trusted() -> None:
    from aegis.api.app import client_ip

    # A visitor can put anything at the left of X-Forwarded-For; with no trusted
    # proxies the header must not choose the rate-limit bucket.
    assert client_ip(_req("1.1.1.1"), 0) == "10.9.9.9"  # type: ignore[arg-type]
    # Behind two trusted proxies the client is the second entry from the right.
    spoofed = "6.6.6.6, 203.0.113.7, 10.0.0.1"
    assert client_ip(_req(spoofed), 2) == "203.0.113.7"  # type: ignore[arg-type]
    # Fewer entries than trusted hops: fall back to the peer.
    assert client_ip(_req("203.0.113.7"), 2) == "10.9.9.9"  # type: ignore[arg-type]
