"""Gemini REST client (free tier).

Plain ``httpx`` against ``v1beta/models/{model}:generateContent`` rather than an
SDK: the surface we need is one POST, and owning it lets us honour the
server's ``retryDelay`` and surface every wait to the UI.

Failure policy, in order:

* 400 while a schema is attached: the model or API version may not accept that
  schema dialect, so step down ``responseJsonSchema`` -> ``responseSchema`` ->
  no schema (the JSON is then parsed out of the text). Remembered per model.
* 429 / 5xx / timeouts: full-jitter exponential backoff, never shorter than
  the server's ``retryDelay``, with a bound on the total wait. ``on_wait`` is
  called before each sleep so callers can show "waiting for the model".
* Anything persistent: try the fallback model, then raise ``ModelUnavailable``.

The key travels only in the ``x-goog-api-key`` header; it is never put in a
URL, a log line or an error message.
"""

from __future__ import annotations

import asyncio
import json
import random
import re
import time
from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from typing import Any

import httpx

from aegis.core.logging import get_logger
from aegis.llm.base import ModelUnavailable, WaitHook

log = get_logger(__name__)

API_ROOT = "https://generativelanguage.googleapis.com/v1beta"

_RETRY_STATUSES = frozenset({429, 500, 502, 503, 504})
# Index into this tuple is the per-model "schema dialect" the API accepted.
_SCHEMA_MODES: tuple[str | None, ...] = ("responseJsonSchema", "responseSchema", None)
# Keys the OpenAPI-subset ``responseSchema`` understands; anything else is dropped.
_OPENAPI_KEYS = frozenset(
    {"type", "format", "description", "nullable", "enum", "properties", "required",
     "items", "minItems", "maxItems", "anyOf", "propertyOrdering"}
)
_DURATION = re.compile(r"^\s*(\d+(?:\.\d+)?)s\s*$")

Sleep = Callable[[float], Awaitable[None]]


class _ModelFailed(ModelUnavailable):
    """This model will not answer now; the caller may try the next model."""


class _Unreadable(ValueError):
    """The reply arrived but holds no JSON object."""


# Set by ``BudgetedLLM`` for the duration of one call. Every HTTP request,
# including retries, schema step-downs and the fallback model, awaits it first,
# so the run and daily caps count real requests, not logical calls.
REQUEST_HOOK: ContextVar[Callable[[], Awaitable[None]] | None] = ContextVar(
    "aegis_llm_request_hook", default=None
)


class GeminiLLM:
    def __init__(
        self,
        *,
        api_key: str,
        model: str,
        fallback_model: str | None = None,
        temperature: float = 0.2,
        timeout_s: float = 90.0,
        max_retries: int = 4,
        max_total_wait_s: float = 150.0,
        base_delay_s: float = 2.0,
        max_delay_s: float = 30.0,
        max_requests: int | None = None,
        sleep: Sleep = asyncio.sleep,
    ) -> None:
        if not api_key.strip():
            raise ValueError("api_key is empty")
        self._key = api_key.strip()
        self._models = [model] + (
            [fallback_model] if fallback_model and fallback_model != model else []
        )
        self._temperature = temperature
        self._timeout_s = timeout_s
        self._max_retries = max_retries
        self._max_total_wait_s = max_total_wait_s
        self._base_delay_s = base_delay_s
        self._max_delay_s = max_delay_s
        # A hard ceiling on HTTP requests per model per call, step-downs and
        # bad-JSON re-asks included. The breaker sets 1 so a break job costs
        # exactly the one model unit the control plane reserved for it.
        self._max_requests = max_requests
        self._sleep = sleep
        self._mode: dict[str, int] = {}
        # For the smoke check and diagnostics: which model answered last, and
        # short key-free reasons for the most recent failure.
        self.last_model: str | None = None
        self.last_failures: list[str] = []

    @property
    def model_name(self) -> str:
        return self._models[0]

    def __repr__(self) -> str:  # never show the key
        return f"GeminiLLM(models={self._models!r})"

    async def generate_json(
        self,
        *,
        system: str,
        prompt: str,
        schema: dict[str, Any],
        purpose: str,
        on_wait: WaitHook | None = None,
    ) -> dict[str, Any]:
        reasons: list[str] = []
        async with httpx.AsyncClient(timeout=self._timeout_s) as client:
            for model in self._models:
                try:
                    out = await self._generate_with(
                        client, model, system, prompt, schema, on_wait
                    )
                except _ModelFailed as exc:
                    reasons.append(f"{model}: {exc.message}")
                    log.warning("model failed", model=model, purpose=purpose, reason=exc.message)
                    continue
                self.last_model = model
                self.last_failures = reasons  # earlier models that failed, if any
                return out
        self.last_failures = reasons
        raise ModelUnavailable(
            "The model is unavailable right now", context={"tried": reasons, "purpose": purpose}
        )

    async def list_models(self) -> list[str]:
        """Names of models that support ``generateContent`` (for the smoke check)."""
        names: list[str] = []
        token: str | None = None
        async with httpx.AsyncClient(timeout=self._timeout_s) as client:
            for _ in range(10):  # bounded pagination
                params = {"pageSize": "1000", **({"pageToken": token} if token else {})}
                resp = await client.get(
                    f"{API_ROOT}/models", headers={"x-goog-api-key": self._key}, params=params
                )
                if resp.status_code != 200:
                    raise ModelUnavailable(f"listing models failed with HTTP {resp.status_code}")
                data = resp.json()
                for m in data.get("models", []):
                    if "generateContent" in m.get("supportedGenerationMethods", []):
                        names.append(str(m.get("name", "")).removeprefix("models/"))
                token = data.get("nextPageToken")
                if not token:
                    break
        return names

    # ------------------------------------------------------------------ #

    async def _generate_with(
        self,
        client: httpx.AsyncClient,
        model: str,
        system: str,
        prompt: str,
        schema: dict[str, Any],
        on_wait: WaitHook | None,
    ) -> dict[str, Any]:
        url = f"{API_ROOT}/models/{model}:generateContent"
        # The bound covers time spent in requests as well as sleeps, so a model
        # that keeps timing out cannot hold a run for many minutes.
        started = time.monotonic()
        slept = 0.0
        tries = 0
        sent = 0
        while True:
            if self._max_requests is not None and sent >= self._max_requests:
                raise _ModelFailed(f"request ceiling of {self._max_requests} reached")
            sent += 1
            mode = _SCHEMA_MODES[self._mode.get(model, 0)]
            body = self._body(system, prompt, schema, mode)
            hint = 0.0
            hook = REQUEST_HOOK.get()
            if hook is not None:
                await hook()  # may raise ModelBudgetExhausted; never retried
            try:
                resp = await client.post(url, headers={"x-goog-api-key": self._key}, json=body)
            except httpx.TimeoutException:
                reason = "the model took too long"
            except httpx.TransportError:
                reason = "the model could not be reached"
            else:
                status = resp.status_code
                if status == 200:
                    try:
                        return _parse_reply(resp.json())
                    except (_Unreadable, json.JSONDecodeError):
                        tries += 1
                        if tries > self._max_retries:
                            raise _ModelFailed("the replies were not valid JSON") from None
                        continue  # ask again straight away; nothing to wait for
                if status == 400 and mode is not None:
                    # The schema dialect was refused; step down and ask again.
                    self._mode[model] = self._mode.get(model, 0) + 1
                    log.info("schema mode refused", model=model, mode=mode)
                    continue
                if status not in _RETRY_STATUSES:
                    raise _ModelFailed(f"HTTP {status}")
                reason = "rate limited" if status == 429 else "server error"
                hint = _retry_hint(resp)

            tries += 1
            if tries > self._max_retries:
                raise _ModelFailed(f"gave up after {tries} tries ({reason})")
            jitter = random.uniform(  # noqa: S311 - jitter, not crypto
                0, min(self._max_delay_s, self._base_delay_s * (2 ** (tries - 1)))
            )
            delay = max(hint, jitter)
            spent = max(slept, time.monotonic() - started)
            if spent + delay > self._max_total_wait_s:
                raise _ModelFailed(f"{reason}; the next retry would wait too long")
            if on_wait is not None:
                await on_wait(delay, reason)
            await self._sleep(delay)
            slept += delay

    def _body(
        self, system: str, prompt: str, schema: dict[str, Any], mode: str | None
    ) -> dict[str, Any]:
        gen: dict[str, Any] = {
            "responseMimeType": "application/json",
            "temperature": self._temperature,
        }
        if mode == "responseJsonSchema":
            gen[mode] = schema
        elif mode == "responseSchema":
            gen[mode] = to_openapi_schema(schema)
        else:
            system = (
                f"{system}\n\nReply with exactly one JSON object that matches this JSON "
                f"Schema:\n{json.dumps(schema)}"
            )
        return {
            "system_instruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": gen,
        }


def to_openapi_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """JSON Schema -> the OpenAPI subset ``responseSchema`` accepts."""
    out: dict[str, Any] = {}
    for key, value in schema.items():
        if key not in _OPENAPI_KEYS:
            continue
        if key == "type" and isinstance(value, str):
            out[key] = value.upper()
        elif key == "properties" and isinstance(value, dict):
            out[key] = {k: to_openapi_schema(v) for k, v in value.items()}
        elif key == "items" and isinstance(value, dict):
            out[key] = to_openapi_schema(value)
        elif key == "anyOf" and isinstance(value, list):
            out[key] = [to_openapi_schema(v) for v in value]
        else:
            out[key] = value
    return out


def _retry_hint(resp: httpx.Response) -> float:
    """Seconds the server asked us to wait, from RetryInfo or Retry-After."""
    try:
        details = resp.json().get("error", {}).get("details", [])
    except (json.JSONDecodeError, AttributeError):
        details = []
    for d in details if isinstance(details, list) else []:
        if isinstance(d, dict) and isinstance(d.get("retryDelay"), str):
            m = _DURATION.match(d["retryDelay"])
            if m:
                return float(m.group(1))
    header = resp.headers.get("retry-after", "")
    try:
        return max(0.0, float(header))
    except ValueError:
        return 0.0


def _parse_reply(data: Any) -> dict[str, Any]:
    if not isinstance(data, dict):
        raise _Unreadable("reply is not an object")
    candidates = data.get("candidates") or []
    if not candidates:
        raise _Unreadable("no candidates (the reply may have been blocked)")
    parts = (candidates[0].get("content") or {}).get("parts") or []
    text = "".join(
        str(p.get("text", "")) for p in parts if isinstance(p, dict) and not p.get("thought")
    )
    return parse_json_object(text)


def parse_json_object(text: str) -> dict[str, Any]:
    """Parse one JSON object, tolerating code fences or prose around it."""
    text = text.strip()
    try:
        value = json.loads(text)
    except json.JSONDecodeError:
        start, end = text.find("{"), text.rfind("}")
        if start < 0 or end <= start:
            raise _Unreadable("no JSON object in reply") from None
        value = json.loads(text[start : end + 1])
    if not isinstance(value, dict):
        raise _Unreadable("reply is not a JSON object")
    return value
