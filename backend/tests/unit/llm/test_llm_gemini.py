"""Gemini client: schema fallback, backoff, model fallback, budget, factory, smoke."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest
import respx

from aegis.llm import factory, smoke
from aegis.llm.base import ModelBudgetExhausted, ModelUnavailable
from aegis.llm.budget import BudgetedLLM
from aegis.llm.fake import ScriptedLLM
from aegis.llm.gemini import API_ROOT, GeminiLLM, to_openapi_schema

KEY = "AIzaTESTKEY0000000000000000000000"
PRIMARY, FALLBACK = "gemini-primary", "gemini-fallback"
URL = f"{API_ROOT}/models/{PRIMARY}:generateContent"
FB_URL = f"{API_ROOT}/models/{FALLBACK}:generateContent"
SCHEMA = {"type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"],
          "additionalProperties": False}


def reply(obj: Any, *, raw: str | None = None) -> httpx.Response:
    text = raw if raw is not None else json.dumps(obj)
    return httpx.Response(200, json={"candidates": [{"content": {"parts": [
        {"text": "thinking...", "thought": True}, {"text": text}]}}]})


def error(status: int, retry_delay: str | None = None) -> httpx.Response:
    details = [{"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": retry_delay}]
    return httpx.Response(status, json={"error": {"code": status, "message": "nope",
                                                  "details": details if retry_delay else []}})


class Waits:
    def __init__(self) -> None:
        self.sleeps: list[float] = []
        self.waits: list[tuple[float, str]] = []

    async def sleep(self, s: float) -> None:
        self.sleeps.append(s)

    async def on_wait(self, s: float, reason: str) -> None:
        self.waits.append((s, reason))


def client(w: Waits, **kw: Any) -> GeminiLLM:
    return GeminiLLM(api_key=KEY, model=PRIMARY, fallback_model=FALLBACK, sleep=w.sleep, **kw)


async def ask(llm: GeminiLLM, w: Waits) -> dict[str, Any]:
    return await llm.generate_json(system="sys", prompt="p", schema=SCHEMA, purpose="t",
                                   on_wait=w.on_wait)


@respx.mock
async def test_success_sends_schema_and_key_header_and_skips_thoughts() -> None:
    route = respx.post(URL).mock(return_value=reply({"ok": True}))
    w = Waits()
    llm = client(w)
    assert await ask(llm, w) == {"ok": True}
    req = route.calls[0].request
    assert req.headers["x-goog-api-key"] == KEY
    assert KEY not in str(req.url)
    body = json.loads(req.content)
    assert body["system_instruction"]["parts"][0]["text"] == "sys"
    assert body["contents"] == [{"role": "user", "parts": [{"text": "p"}]}]
    assert body["generationConfig"]["responseMimeType"] == "application/json"
    assert body["generationConfig"]["responseJsonSchema"] == SCHEMA
    assert llm.last_model == PRIMARY and w.waits == []


@respx.mock
async def test_400_steps_down_schema_dialects_then_parses_text() -> None:
    route = respx.post(URL).mock(side_effect=[
        httpx.Response(400, json={"error": {"message": "bad schema"}}),
        httpx.Response(400, json={"error": {"message": "bad schema"}}),
        reply(None, raw='Sure:\n```json\n{"ok": true}\n```'),
    ])
    w = Waits()
    llm = client(w)
    assert await ask(llm, w) == {"ok": True}
    bodies = [json.loads(c.request.content)["generationConfig"] for c in route.calls]
    assert "responseJsonSchema" in bodies[0]
    assert bodies[1]["responseSchema"] == {"type": "OBJECT", "properties": {
        "ok": {"type": "BOOLEAN"}}, "required": ["ok"]}
    assert "responseSchema" not in bodies[2] and "responseJsonSchema" not in bodies[2]
    third = json.loads(route.calls[2].request.content)
    assert "JSON Schema" in third["system_instruction"]["parts"][0]["text"]
    assert w.sleeps == []  # schema refusals are not waits
    # The accepted dialect is remembered for the next call.
    route.side_effect = [reply({"ok": True})]
    await ask(llm, w)
    assert "responseJsonSchema" not in json.loads(route.calls[-1].request.content)[
        "generationConfig"]


@respx.mock
async def test_429_honours_retry_delay_and_emits_wait() -> None:
    respx.post(URL).mock(side_effect=[error(429, "8s"), reply({"ok": True})])
    w = Waits()
    assert await ask(client(w), w) == {"ok": True}
    assert w.waits == [(8.0, "rate limited")]
    assert w.sleeps == [8.0]


@respx.mock
async def test_backoff_is_full_jitter_and_bounded_by_max_delay() -> None:
    respx.post(URL).mock(side_effect=[error(500), error(503), error(500), reply({"ok": 1})])
    w = Waits()
    await ask(client(w, base_delay_s=1.0, max_delay_s=3.0), w)
    assert len(w.sleeps) == 3
    for i, s in enumerate(w.sleeps):
        assert 0 <= s <= min(3.0, 2**i)
    assert [r for _, r in w.waits] == ["server error"] * 3


@respx.mock
async def test_repeated_503_falls_back_to_the_second_model() -> None:
    primary = respx.post(URL).mock(return_value=error(503))
    respx.post(FB_URL).mock(return_value=reply({"ok": True}))
    w = Waits()
    llm = client(w, max_retries=2)
    assert await ask(llm, w) == {"ok": True}
    assert primary.call_count == 3  # first try + 2 retries
    assert llm.last_model == FALLBACK
    assert len(w.waits) == 2


@respx.mock
async def test_huge_retry_delay_gives_up_without_sleeping() -> None:
    respx.post(URL).mock(return_value=error(429, "3600s"))
    respx.post(FB_URL).mock(return_value=error(429, "3600s"))
    w = Waits()
    llm = client(w, max_total_wait_s=60)
    with pytest.raises(ModelUnavailable) as info:
        await ask(llm, w)
    assert w.sleeps == []
    assert info.value.message == "The model is unavailable right now"
    assert KEY not in repr(info.value.to_dict()) and KEY not in str(llm.last_failures)
    assert KEY not in repr(llm)


@respx.mock
async def test_persistent_failure_and_transport_errors_raise_model_unavailable() -> None:
    respx.post(URL).mock(side_effect=httpx.ConnectError("boom"))
    respx.post(FB_URL).mock(return_value=httpx.Response(404, json={}))
    w = Waits()
    llm = client(w, max_retries=1)
    with pytest.raises(ModelUnavailable):
        await ask(llm, w)
    assert llm.last_failures[1] == f"{FALLBACK}: HTTP 404"
    assert w.waits[0][1] == "the model could not be reached"


@respx.mock
async def test_unreadable_reply_is_asked_again_without_waiting() -> None:
    respx.post(URL).mock(side_effect=[reply(None, raw="no json here"), reply({"ok": True})])
    w = Waits()
    assert await ask(client(w), w) == {"ok": True}
    assert w.sleeps == []


def test_openapi_schema_drops_unsupported_keys() -> None:
    out = to_openapi_schema({"type": "array", "items": {"type": "string", "$id": "x"},
                             "additionalProperties": False})
    assert out == {"type": "ARRAY", "items": {"type": "STRING"}}


# --------------------------------------------------------------------------- #
# budget                                                                       #
# --------------------------------------------------------------------------- #


class Counter:
    def __init__(self, cap: int) -> None:
        self.n, self.cap = 0, cap

    async def count_model_call(self, run_id: str) -> int:
        self.n += 1
        if self.n > self.cap:
            raise ModelBudgetExhausted("spent")
        return self.n


async def test_budget_counts_before_each_call_and_refuses_when_spent() -> None:
    inner = ScriptedLLM({"x": [{"a": 1}, {"a": 2}]})
    llm = BudgetedLLM(inner, Counter(cap=1), "run_1")
    assert llm.model_name == "fake-model"
    assert await llm.generate_json(system="s", prompt="p", schema={}, purpose="x") == {"a": 1}
    with pytest.raises(ModelBudgetExhausted):
        await llm.generate_json(system="s", prompt="p", schema={}, purpose="x")
    assert len(inner.calls) == 1  # the refused call never reached the model


@respx.mock
async def test_budget_counts_every_http_request_including_retries_and_fallback() -> None:
    # Without per-request counting a run could make many real requests (retries,
    # the fallback model) while being charged for one.
    primary = respx.post(URL).mock(return_value=error(503))
    fallback = respx.post(FB_URL).mock(return_value=reply({"ok": True}))
    w = Waits()
    counter = Counter(cap=100)
    llm = BudgetedLLM(client(w, max_retries=2), counter, "run_1")
    assert await llm.generate_json(system="s", prompt="p", schema=SCHEMA, purpose="x") == {
        "ok": True
    }
    requests = primary.call_count + fallback.call_count
    assert requests == 4
    assert counter.n == requests

    stopped = Counter(cap=2)
    with pytest.raises(ModelBudgetExhausted):
        await BudgetedLLM(client(Waits(), max_retries=5), stopped, "run_2").generate_json(
            system="s", prompt="p", schema=SCHEMA, purpose="x"
        )


@respx.mock
async def test_request_ceiling_stops_schema_step_downs_and_re_asks() -> None:
    # The breaker is charged one model unit, so a refused schema dialect must not
    # turn into two more requests.
    route = respx.post(URL).mock(return_value=error(400))
    llm = GeminiLLM(api_key=KEY, model=PRIMARY, fallback_model=None, max_retries=0,
                    max_requests=1, sleep=Waits().sleep)
    with pytest.raises(ModelUnavailable):
        await llm.generate_json(system="s", prompt="p", schema=SCHEMA, purpose="break")
    assert route.call_count == 1


# --------------------------------------------------------------------------- #
# factory and smoke                                                            #
# --------------------------------------------------------------------------- #


@pytest.fixture
def clean_env(monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    for name in ("GEMINI_API_KEY", "GOOGLE_API_KEY", "AEGIS_GEMINI_MODEL",
                 "AEGIS_GEMINI_FALLBACK_MODEL"):
        monkeypatch.delenv(name, raising=False)
    return monkeypatch


def test_factory_returns_none_without_a_key(clean_env: pytest.MonkeyPatch) -> None:
    assert factory.build_llm() is None
    clean_env.setenv("GEMINI_API_KEY", "   ")
    assert factory.build_llm() is None


def test_factory_reads_env_and_defaults(clean_env: pytest.MonkeyPatch) -> None:
    clean_env.setenv("GOOGLE_API_KEY", KEY)
    llm = factory.build_llm()
    assert isinstance(llm, GeminiLLM)
    assert llm.model_name == factory.DEFAULT_MODEL == "gemini-3.5-flash-lite"
    assert llm._models[1] == factory.DEFAULT_FALLBACK_MODEL == "gemini-4-hydrogen"
    clean_env.setenv("AEGIS_GEMINI_MODEL", "gemini-other")
    assert factory.build_llm().model_name == "gemini-other"  # type: ignore[union-attr]


def test_factory_accepts_duck_typed_settings(clean_env: pytest.MonkeyPatch) -> None:
    class Secret:
        def get_secret_value(self) -> str:
            return KEY

    class Settings:
        gemini_api_key = Secret()
        gemini_model = "gemini-from-settings"

    llm = factory.build_llm(Settings())
    assert llm is not None and llm.model_name == "gemini-from-settings"


async def test_smoke_without_key_says_not_configured(
    clean_env: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    assert await smoke._main() == 1
    assert capsys.readouterr().out.strip() == "gemini key: not configured"


@respx.mock
async def test_smoke_prints_model_latency_ok_and_never_the_key(
    clean_env: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    clean_env.setenv("GEMINI_API_KEY", KEY)
    clean_env.setenv("AEGIS_GEMINI_MODEL", PRIMARY)
    respx.post(URL).mock(return_value=reply({"ok": True}))
    assert await smoke._main() == 0
    out = capsys.readouterr().out
    assert out.startswith(f"model: {PRIMARY}  latency_ms: ") and out.strip().endswith("result: ok")
    assert KEY not in out


@respx.mock
async def test_smoke_lists_flash_models_when_the_model_is_refused(
    clean_env: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    clean_env.setenv("GEMINI_API_KEY", KEY)
    clean_env.setenv("AEGIS_GEMINI_MODEL", PRIMARY)
    clean_env.setenv("AEGIS_GEMINI_FALLBACK_MODEL", FALLBACK)
    respx.post(URL).mock(return_value=httpx.Response(404, json={}))
    respx.post(FB_URL).mock(return_value=httpx.Response(404, json={}))
    respx.get(f"{API_ROOT}/models").mock(return_value=httpx.Response(200, json={"models": [
        {"name": "models/gemini-9-flash", "supportedGenerationMethods": ["generateContent"]},
        {"name": "models/gemini-9-pro", "supportedGenerationMethods": ["generateContent"]},
        {"name": "models/embed-flash", "supportedGenerationMethods": ["embedContent"]},
    ]}))
    assert await smoke._main() == 1
    out = capsys.readouterr().out
    assert "result: fail" in out and "gemini-9-flash" in out
    assert "gemini-9-pro" not in out and "embed-flash" not in out and KEY not in out
