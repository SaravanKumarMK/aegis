"""User-journey probes. Each step is something a visitor would notice.

Voting: the vote page loads, a vote returns the voted state, the vote reaches
Postgres within 15 s, the result page loads and its socket.io feed reports
scores. Online Boutique: home lists products, a product page shows an ad and
recommendations, add to cart, the cart shows it, change currency, checkout
completes with an order id.

Cookies and redirects are handled by hand: the testbeds are addressed by
dotless names (``tb-app``) or bare IPs, which ``http.cookiejar`` treats
inconsistently.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import re
import secrets
import time
import zlib
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from urllib.parse import urljoin, urlsplit

import httpx

from aegis.contracts.testbed import ProbeResult, ProbeStep, Sample
from aegis.core.logging import get_logger
from aegis.testbed.docker_ops import CmdResult

log = get_logger(__name__)
DbQuery = Callable[[str], Awaitable[CmdResult]]
REQUEST_TIMEOUT_S = 10.0
# A testbed page is tens of KB; anything near this is a fault or an attack on
# the agent's memory, so the step fails rather than buffering it.
MAX_BODY_BYTES = 2_000_000
# One request, connect to last byte. The per-read timeout alone lets a server
# drip bytes forever.
REQUEST_DEADLINE_S = 30.0
VOTE_TO_DB_S = 15.0
_PRODUCT = re.compile(r'href="[^"]*/product/([A-Z0-9]{6,})"')


@dataclass(frozen=True, slots=True)
class ProbeTarget:
    app_url: str  # base of the app, e.g. http://tb-app:8080/app (no trailing slash)
    results_url: str | None = None
    db_query: DbQuery | None = None  # runs SQL in the voting db container


class StepFailed(Exception):
    def __init__(self, detail: str, status: int | None = None) -> None:
        super().__init__(detail)
        self.detail = detail
        self.status = status


@dataclass
class _Browser:
    client: httpx.AsyncClient
    cookies: dict[str, str] = field(default_factory=dict)

    async def request(
        self, method: str, url: str, data: dict[str, str] | None = None, *, body: str | None = None
    ) -> httpx.Response:
        origin = urlsplit(url)[:2]
        for _ in range(6):
            headers: dict[str, str] = {}
            if self.cookies:
                headers["Cookie"] = "; ".join(f"{k}={v}" for k, v in self.cookies.items())
            req = self.client.build_request(method, url, data=data, content=body,
                                            headers=headers)
            resp = await read_capped(self.client, req)
            for name, value in resp.cookies.items():
                self.cookies[name] = value
            if resp.status_code in (301, 302, 303, 307, 308) and "location" in resp.headers:
                url = urljoin(url, resp.headers["location"])
                # Testbed code is untrusted: a redirect must not walk the probe
                # out of the testbed (SSRF), least of all a 307 replaying a POST.
                if urlsplit(url)[:2] != origin:
                    raise StepFailed(f"redirect leaves {origin[0]}://{origin[1]}",
                                     resp.status_code)
                if resp.status_code != 307:
                    method, data, body = "GET", None, None
                continue
            return resp
        raise StepFailed("too many redirects")


async def _read_body(resp: httpx.Response) -> list[bytes]:
    if not isinstance(resp.stream, httpx.AsyncByteStream) or hasattr(resp, "_content"):
        # Already in memory (in-process transports read the body themselves),
        # so only the cap is left to apply. Network responses never take this.
        if len(resp.content) > MAX_BODY_BYTES:
            raise StepFailed(f"response larger than {MAX_BODY_BYTES} bytes", resp.status_code)
        return [resp.content]
    encoding = resp.headers.get("content-encoding", "identity").strip().lower()
    if encoding in ("gzip", "x-gzip"):
        inflater: zlib._Decompress | None = zlib.decompressobj(16 + zlib.MAX_WBITS)
    elif encoding == "deflate":
        inflater = zlib.decompressobj()
    elif encoding in ("", "identity"):
        inflater = None
    else:
        raise StepFailed(f"unsupported content encoding {encoding[:20]}", resp.status_code)
    chunks: list[bytes] = []
    size = 0
    raw_size = 0

    def take(data: bytes) -> None:
        nonlocal size
        size += len(data)
        if size > MAX_BODY_BYTES:
            raise StepFailed(f"response larger than {MAX_BODY_BYTES} bytes", resp.status_code)
        chunks.append(data)

    try:
        async for raw in resp.aiter_raw():
            raw_size += len(raw)
            if raw_size > MAX_BODY_BYTES:
                raise StepFailed(f"response larger than {MAX_BODY_BYTES} bytes",
                                 resp.status_code)
            if inflater is None:
                take(raw)
                continue
            if inflater.eof:
                break  # trailing bytes after the stream end are ignored
            data = raw
            while data and not inflater.eof:
                # max_length bounds what one call may inflate to.
                take(inflater.decompress(data, MAX_BODY_BYTES - size + 1))
                data = inflater.unconsumed_tail
        if inflater is not None and not inflater.eof:
            take(inflater.flush())
    except zlib.error:
        raise StepFailed("corrupt compressed body", resp.status_code) from None
    return chunks


async def read_capped(client: httpx.AsyncClient, req: httpx.Request) -> httpx.Response:
    """Send ``req`` and read at most ``MAX_BODY_BYTES`` of the decoded body.

    The probe asks for an uncompressed body. A server that compresses anyway
    is decoded here, incrementally and capped, so a small compressed bomb
    cannot inflate past the cap inside one chunk. The whole exchange has one
    deadline.
    """
    req.headers["Accept-Encoding"] = "identity"
    try:
        async with asyncio.timeout(REQUEST_DEADLINE_S):
            resp = await client.send(req, stream=True)
            try:
                chunks = await _read_body(resp)
            finally:
                await resp.aclose()
    except TimeoutError:
        raise StepFailed(f"no complete response in {REQUEST_DEADLINE_S:.0f}s") from None
    # The body is decoded here, so drop the encoding headers or the copy
    # would decode it again.
    headers = [(k, v) for k, v in resp.headers.multi_items()
               if k.lower() not in ("content-encoding", "content-length", "transfer-encoding")]
    return httpx.Response(resp.status_code, headers=headers, content=b"".join(chunks),
                          request=req)


async def _fetch(client: httpx.AsyncClient, url: str, post: str | None = None) -> httpx.Response:
    method = "GET" if post is None else "POST"
    return await read_capped(client, client.build_request(method, url, content=post))


class _Journey:
    def __init__(self) -> None:
        self.steps: list[ProbeStep] = []

    async def step(self, name: str, fn: Callable[[], Awaitable[str]]) -> bool:
        t0 = time.perf_counter()
        status: int | None
        try:
            detail = await fn()
            ok, status = True, 200
        except StepFailed as exc:
            ok, status, detail = False, exc.status, exc.detail
        except httpx.HTTPError as exc:
            ok, status, detail = False, None, f"{type(exc).__name__}: {exc}"[:300]
        ms = round((time.perf_counter() - t0) * 1000, 1)
        self.steps.append(ProbeStep(name=name, ok=ok, status=status, latency_ms=ms,
                                    detail=detail[:300]))
        return ok

    def result(self) -> ProbeResult:
        return ProbeResult(ok=all(s.ok for s in self.steps) and bool(self.steps),
                           at=time.time(), steps=self.steps)


def _expect(resp: httpx.Response, *needles: str) -> str:
    if resp.status_code != 200:
        raise StepFailed(f"HTTP {resp.status_code}", resp.status_code)
    for n in needles:
        if n not in resp.text:
            raise StepFailed(f"page is missing {n!r}", resp.status_code)
    return f"HTTP 200, {len(resp.content)} bytes"


# ------------------------------------------------------------------ voting


async def _socketio_scores(client: httpx.AsyncClient, base: str) -> str:
    url = f"{base}/socket.io/?EIO=4&transport=polling"
    r = await _fetch(client, url)
    if r.status_code != 200 or not r.text.startswith("0"):
        raise StepFailed(f"socket.io handshake HTTP {r.status_code}", r.status_code)
    sid = json.loads(r.text[1:])["sid"]
    r = await _fetch(client, f"{url}&sid={sid}", post="40")
    if r.status_code != 200:
        raise StepFailed(f"socket.io connect HTTP {r.status_code}", r.status_code)
    deadline = time.monotonic() + 6
    while time.monotonic() < deadline:
        r = await _fetch(client, f"{url}&sid={sid}")
        if r.status_code != 200:
            raise StepFailed(f"socket.io poll HTTP {r.status_code}", r.status_code)
        for packet in r.text.split("\x1e"):
            if packet.startswith('42["scores"'):
                payload = json.loads(packet[2:])[1]
                scores = json.loads(payload) if isinstance(payload, str) else payload
                return f"scores a={scores.get('a', 0)} b={scores.get('b', 0)}"
    raise StepFailed("socket.io feed sent no scores within 6 s")


async def probe_voting(target: ProbeTarget, client: httpx.AsyncClient) -> ProbeResult:
    j = _Journey()
    browser = _Browser(client)
    voter = secrets.token_hex(8)
    browser.cookies["voter_id"] = voter
    choice = secrets.choice("ab")
    app = target.app_url

    async def vote_page() -> str:
        return _expect(await browser.request("GET", f"{app}/"), 'name="vote"')

    async def cast() -> str:
        resp = await browser.request("POST", f"{app}/", {"vote": choice})
        return _expect(resp, f'var vote = "{choice}"')

    async def reached_db() -> str:
        if target.db_query is None:
            raise StepFailed("no database access configured")
        deadline = time.monotonic() + VOTE_TO_DB_S
        last = ""
        while time.monotonic() < deadline:
            # voter is our own hex token, never caller input.
            res = await target.db_query(f"SELECT vote FROM votes WHERE id = '{voter}'")  # noqa: S608
            last = res.output.strip()
            if res.ok and last == choice:
                return "vote stored in Postgres"
            await asyncio.sleep(1)
        raise StepFailed(f"vote not in Postgres after {VOTE_TO_DB_S:.0f} s ({last[:120]})")

    async def result_page() -> str:
        assert target.results_url is not None
        return _expect(await browser.request("GET", f"{target.results_url}/"), "statsCtrl")

    async def feed() -> str:
        assert target.results_url is not None
        return await _socketio_scores(client, target.results_url)

    if await j.step("vote page loads", vote_page) and await j.step("cast a vote", cast):
        await j.step("vote reaches the database", reached_db)
    if target.results_url and await j.step("result page loads", result_page):
        await j.step("live results feed", feed)
    return j.result()


# --------------------------------------------------------------- boutique


async def probe_boutique(target: ProbeTarget, client: httpx.AsyncClient) -> ProbeResult:
    j = _Journey()
    browser = _Browser(client)
    app = target.app_url
    product: list[str] = []

    async def home() -> str:
        resp = await browser.request("GET", f"{app}/")
        _expect(resp, "hot-products")
        ids = _PRODUCT.findall(resp.text)
        if not ids:
            raise StepFailed("home page lists no products", resp.status_code)
        product.append(secrets.choice(ids))
        return f"{len(set(ids))} products listed"

    async def product_page() -> str:
        resp = await browser.request("GET", f"{app}/product/{product[0]}")
        _expect(resp, "Add To Cart")
        if "<strong>Ad</strong>" not in resp.text:
            raise StepFailed("product page shows no ad", resp.status_code)
        if "You May Also Like" not in resp.text:
            raise StepFailed("product page shows no recommendations", resp.status_code)
        return "product, ad and recommendations shown"

    async def add_to_cart() -> str:
        resp = await browser.request(
            "POST", f"{app}/cart", {"product_id": product[0], "quantity": "1"}
        )
        return _expect(resp, product[0])

    async def view_cart() -> str:
        resp = await browser.request("GET", f"{app}/cart")
        _expect(resp, product[0], "Place Order")
        return "cart shows the item"

    async def currency() -> str:
        resp = await browser.request("POST", f"{app}/setCurrency", {"currency_code": "EUR"})
        _expect(resp)
        if "€" not in resp.text:
            raise StepFailed("prices not shown in EUR", resp.status_code)
        return "prices shown in EUR"

    async def checkout() -> str:
        year = str(time.gmtime().tm_year + 1)
        resp = await browser.request("POST", f"{app}/cart/checkout", {
            "email": "someone@example.com", "street_address": "1600 Amphitheatre Parkway",
            "zip_code": "94043", "city": "Mountain View", "state": "CA",
            "country": "United States", "credit_card_number": "4432801561520454",
            "credit_card_expiration_month": "1", "credit_card_expiration_year": year,
            "credit_card_cvv": "672",
        })
        _expect(resp, "Your order is complete")
        m = re.search(r"Confirmation #\s*</div>\s*<div[^>]*>\s*([^<\s]+)", resp.text)
        if not m:
            raise StepFailed("order page has no order id", resp.status_code)
        return f"order {m.group(1)}"

    for name, fn in (
        ("home lists products", home),
        ("product page", product_page),
        ("add to cart", add_to_cart),
        ("cart shows item", view_cart),
        ("change currency", currency),
        ("checkout", checkout),
    ):
        if not await j.step(name, fn):
            break
    return j.result()


JOURNEYS: dict[str, Callable[[ProbeTarget, httpx.AsyncClient], Awaitable[ProbeResult]]] = {
    "voting": probe_voting,
    "boutique": probe_boutique,
}


async def run_probe(testbed_id: str, target: ProbeTarget) -> ProbeResult:
    async with httpx.AsyncClient(
        timeout=REQUEST_TIMEOUT_S, follow_redirects=False, trust_env=False
    ) as client:
        return await JOURNEYS[testbed_id](target, client)


# ------------------------------------------------------------ background


class Prober:
    """Probes every ``interval`` seconds while ``should_run()``; ring of samples."""

    def __init__(
        self,
        probe: Callable[[], Awaitable[ProbeResult | None]],
        should_run: Callable[[], bool],
        *,
        interval: float = 5.0,
        capacity: int = 2000,
    ) -> None:
        self._probe = probe
        self._should_run = should_run
        self._interval = interval
        self.samples: deque[Sample] = deque(maxlen=capacity)
        self.latest: ProbeResult | None = None
        self._task: asyncio.Task[None] | None = None

    def record(self, result: ProbeResult) -> None:
        self.latest = result
        self.samples.append(
            Sample(at=result.at, ok=result.ok,
                   latency_ms=round(sum(s.latency_ms for s in result.steps), 1),
                   failed=result.failed_steps())
        )

    def since(self, since: float) -> list[Sample]:
        return [s for s in self.samples if s.at > since]

    async def _loop(self) -> None:
        while True:
            if self._should_run():
                try:
                    result = await asyncio.wait_for(self._probe(), timeout=60)
                except TimeoutError:
                    result = None
                except Exception as exc:  # one bad probe must not end monitoring
                    log.warning("background probe failed", error=type(exc).__name__)
                    result = None
                if result is not None:
                    self.record(result)
            await asyncio.sleep(self._interval)

    def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._loop(), name="prober")

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None
