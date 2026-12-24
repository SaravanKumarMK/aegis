"""Signature verification edge cases: odd signatures and restart replay."""

from __future__ import annotations

import pytest

from aegis.core.errors import AuthenticationError
from aegis.core.signing import HEADER_SIGNATURE, START_GRACE_S, Keyring, Verifier, sign

KR = Keyring.parse("k1:" + "s" * 40)
NOW = 1_800_000_000.0


def _code(verifier: Verifier, headers: dict[str, str], now: float = NOW) -> str:
    with pytest.raises(AuthenticationError) as info:
        verifier.verify("GET", "/v1/state", headers, b"", now=now)
    return str(info.value.code)


def test_non_ascii_signature_is_a_bad_signature_not_a_crash() -> None:
    headers = sign(KR, "GET", "/v1/state", b"", now=NOW)
    headers[HEADER_SIGNATURE] = "é" * 64
    assert _code(Verifier(KR, started=NOW), headers) == "BAD_SIGNATURE"


def test_request_signed_before_start_is_refused_after_a_restart() -> None:
    # Signed and seen by the old process; the new one has an empty nonce cache.
    headers = sign(KR, "GET", "/v1/state", b"", now=NOW - 60)
    restarted = Verifier(KR, started=NOW)
    assert _code(restarted, headers) == "STALE_REQUEST"


def test_request_signed_within_the_start_grace_is_accepted() -> None:
    headers = sign(KR, "GET", "/v1/state", b"", now=NOW - START_GRACE_S + 1)
    assert Verifier(KR, started=NOW).verify("GET", "/v1/state", headers, b"", now=NOW) == "k1"
