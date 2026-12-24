"""HMAC request signing shared by the API, the runner and the testbed agent.

Every call that crosses a process boundary (API -> runner, API/runner ->
testbed agent) is signed. The canonical string binds the method, the path
(with query), a timestamp, a single-use nonce and a hash of the body, so a
captured request cannot be replayed, retargeted or have its body swapped.

Keys are a keyring ``kid:secret,kid:secret``. The first key signs; every key
verifies. Rotation is: add the new key second, deploy everywhere, move it
first, deploy, drop the old one.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
import time
from collections import OrderedDict
from collections.abc import Mapping
from dataclasses import dataclass

from aegis.core.errors import AuthenticationError, ConfigError

HEADER_KEY_ID = "X-Aegis-Key-Id"
HEADER_TIMESTAMP = "X-Aegis-Timestamp"
HEADER_NONCE = "X-Aegis-Nonce"
HEADER_SIGNATURE = "X-Aegis-Signature"

MAX_SKEW_S = 300
# The nonce cache lives in memory, so a restart forgets it. Requests signed
# before this verifier started could then be replayed within the skew window;
# refusing them costs a caller one retry after a restart. The grace absorbs a
# request signed just before start and clock jitter between processes.
START_GRACE_S = 5
_MIN_SECRET_BYTES = 32
_MAX_NONCES = 20_000


@dataclass(frozen=True, slots=True)
class Keyring:
    keys: tuple[tuple[str, bytes], ...]

    @classmethod
    def parse(cls, raw: str) -> Keyring:
        pairs: list[tuple[str, bytes]] = []
        for item in (p.strip() for p in raw.split(",")):
            if not item:
                continue
            kid, sep, secret = item.partition(":")
            if not sep or not kid or len(secret.encode()) < _MIN_SECRET_BYTES:
                raise ConfigError(
                    "signing keys must be 'kid:secret' with secrets of at least 32 bytes"
                )
            pairs.append((kid, secret.encode()))
        if not pairs:
            raise ConfigError("no signing key configured (AEGIS_SIGNING_KEYS)")
        return cls(tuple(pairs))

    @property
    def active(self) -> tuple[str, bytes]:
        return self.keys[0]

    def get(self, kid: str) -> bytes | None:
        for k, secret in self.keys:
            if k == kid:
                return secret
        return None


def canonical(method: str, path: str, timestamp: str, nonce: str, body: bytes) -> bytes:
    digest = hashlib.sha256(body).hexdigest()
    return f"{method.upper()}\n{path}\n{timestamp}\n{nonce}\n{digest}".encode()


def sign(
    keyring: Keyring, method: str, path: str, body: bytes, *, now: float | None = None
) -> dict[str, str]:
    """Return the headers that authenticate one request.

    ``path`` is the request path including any query string, exactly as the
    receiver will see it (after any reverse-proxy prefix is stripped).
    """
    kid, secret = keyring.active
    ts = str(int(now if now is not None else time.time()))
    nonce = secrets.token_hex(16)
    sig = hmac.new(secret, canonical(method, path, ts, nonce, body), hashlib.sha256).hexdigest()
    return {HEADER_KEY_ID: kid, HEADER_TIMESTAMP: ts, HEADER_NONCE: nonce, HEADER_SIGNATURE: sig}


class NonceCache:
    """Bounded memory of seen nonces. A nonce older than the skew window is
    rejected by the timestamp check anyway, so it can be forgotten."""

    def __init__(self, max_items: int = _MAX_NONCES) -> None:
        self._seen: OrderedDict[str, float] = OrderedDict()
        self._max = max_items

    def check_and_add(self, nonce: str, now: float) -> bool:
        cutoff = now - 2 * MAX_SKEW_S
        while self._seen and next(iter(self._seen.values())) < cutoff:
            self._seen.popitem(last=False)
        if nonce in self._seen:
            return False
        self._seen[nonce] = now
        while len(self._seen) > self._max:
            self._seen.popitem(last=False)
        return True


class Verifier:
    def __init__(
        self, keyring: Keyring, nonces: NonceCache | None = None, *, started: float | None = None
    ) -> None:
        self._keyring = keyring
        self._nonces = nonces or NonceCache()
        self._started = started if started is not None else time.time()

    def verify(
        self,
        method: str,
        path: str,
        headers: Mapping[str, str],
        body: bytes,
        *,
        now: float | None = None,
    ) -> str:
        """Return the key id that signed the request, or raise."""
        now = now if now is not None else time.time()
        lower = {k.lower(): v for k, v in headers.items()}
        kid = lower.get(HEADER_KEY_ID.lower(), "")
        ts = lower.get(HEADER_TIMESTAMP.lower(), "")
        nonce = lower.get(HEADER_NONCE.lower(), "")
        sig = lower.get(HEADER_SIGNATURE.lower(), "")
        if not (kid and ts and nonce and sig):
            raise AuthenticationError("unsigned request", code="UNSIGNED")
        secret = self._keyring.get(kid)
        if secret is None:
            raise AuthenticationError("unknown signing key", code="BAD_SIGNATURE")
        try:
            ts_val = int(ts)
        except ValueError as exc:
            raise AuthenticationError("bad timestamp", code="BAD_SIGNATURE") from exc
        if abs(now - ts_val) > MAX_SKEW_S or ts_val < self._started - START_GRACE_S:
            raise AuthenticationError("stale request", code="STALE_REQUEST")
        if not 16 <= len(nonce) <= 128:
            raise AuthenticationError("bad nonce", code="BAD_SIGNATURE")
        expected = hmac.new(
            secret, canonical(method, path, ts, nonce, body), hashlib.sha256
        ).hexdigest()
        # Bytes, not str: compare_digest raises TypeError on non-ASCII text,
        # which would be an unauthenticated 500.
        if not hmac.compare_digest(expected.encode(), sig.encode("utf-8", "replace")):
            raise AuthenticationError("signature mismatch", code="BAD_SIGNATURE")
        # Checked last so a forged request cannot burn a legitimate nonce.
        if not self._nonces.check_and_add(nonce, now):
            raise AuthenticationError("replayed request", code="REPLAY")
        return kid


__all__ = [
    "HEADER_KEY_ID",
    "HEADER_NONCE",
    "HEADER_SIGNATURE",
    "HEADER_TIMESTAMP",
    "Keyring",
    "NonceCache",
    "Verifier",
    "canonical",
    "sign",
]
