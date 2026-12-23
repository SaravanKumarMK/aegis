"""Breaker retry and verification logic against a fake host."""

from __future__ import annotations

import random
from pathlib import Path
from typing import Any

import pytest
from tb_fakes import SOURCES, no_sleep, probe_result

from aegis.contracts.testbed import ProbeResult
from aegis.llm.base import ModelUnavailable
from aegis.llm.fake import ScriptedLLM
from aegis.testbed.breaker import MAX_ATTEMPTS, Breaker, BreakFailed
from aegis.testbed.catalog import VOTING
from aegis.testbed.vault import Vault
from aegis.testbed.workspace import Workspace


class FakeHost:
    """``probe_plan`` is consumed per probe while the source is mutated; a
    pristine tree always probes healthy."""

    def __init__(self, ws: Workspace, plan: list[bool], build_ok: list[bool] | None = None):
        self.ws = ws
        self.plan = list(plan)
        self.build_ok = list(build_ok or [])
        self.rebuilt: list[str] = []
        self.restored: list[str] = []
        self.recreated = 0

    def _pristine(self) -> bool:
        return all(self.ws.dir_matches_pristine("voting", s.source_dir or "")
                   for s in VOTING.breakable)

    async def rebuild(self, svc: str) -> bool:
        self.rebuilt.append(svc)
        return self.build_ok.pop(0) if self.build_ok else True

    async def restore(self, svc: str) -> None:
        self.restored.append(svc)

    async def probe(self) -> ProbeResult:
        if self._pristine():
            return probe_result(True)
        return probe_result(self.plan.pop(0) if self.plan else False)

    async def wait_recovered(self) -> bool:
        return self._pristine()

    async def recreate_apps(self) -> None:
        self.recreated += 1


@pytest.fixture
def ws(tmp_path: Path) -> Workspace:
    w = Workspace(SOURCES, tmp_path / "work")
    w.init({"voting": "voting-app"})
    return w


@pytest.fixture
def vault(tmp_path: Path) -> Vault:
    v = Vault(tmp_path / "vault")
    v.init()
    return v


def _breaker(ws: Workspace, vault: Vault, host: FakeHost, llm: Any = None, seed: int = 3,
             ) -> Breaker:
    return Breaker(VOTING, ws, vault, host, llm, rng=random.Random(seed), sleep=no_sleep)


def _changed(ws: Workspace) -> list[str]:
    return [s.name for s in VOTING.breakable
            if not ws.dir_matches_pristine("voting", s.source_dir or "")]


async def test_accepts_only_after_consecutive_failures(ws: Workspace, vault: Vault) -> None:
    # Attempt 1: journey still passes -> rejected. Attempt 2: fails, then passes
    # on the second check -> rejected (flaky, not a real fault). Attempt 3 holds.
    host = FakeHost(ws, plan=[True, False, True, False, False, False])
    result = await _breaker(ws, vault, host).run("r1", allow_llm=False)
    assert result.broken and result.attempts == 3
    assert len(host.restored) == 2
    assert host.recreated == 1
    record = vault._load("r1")
    assert set(record) >= {"service", "file", "fault_type", "description", "diff", "method",
                           "attempts", "run_id"}
    assert record["method"] == "mutation" and record["attempts"] == 3
    assert _changed(ws) == [record["service"]]
    assert record["diff"].startswith(f"--- a/{record['file']}")


async def test_build_failure_is_not_a_break(ws: Workspace, vault: Vault) -> None:
    host = FakeHost(ws, plan=[False] * 3, build_ok=[False, True])
    result = await _breaker(ws, vault, host).run("r1", allow_llm=False)
    assert result.attempts == 2
    assert len(host.restored) == 1


async def test_gives_up_after_max_attempts_and_leaves_pristine(ws: Workspace,
                                                               vault: Vault) -> None:
    host = FakeHost(ws, plan=[True] * 100)
    with pytest.raises(BreakFailed) as exc:
        await _breaker(ws, vault, host).run("r1", allow_llm=False)
    assert f"after {MAX_ATTEMPTS} attempts" in exc.value.message
    assert len(host.rebuilt) == MAX_ATTEMPTS
    assert _changed(ws) == []
    assert not vault.exists("r1")


async def test_llm_bug_is_used_when_valid(ws: Workspace, vault: Vault) -> None:
    def invent(prompt: str) -> dict[str, Any]:
        assert "<untrusted>" in prompt
        path = prompt.split("File: ", 1)[1].split(".\n", 1)[0]
        text = ws.read_text("voting", path)
        line = next(ln for ln in text.splitlines() if len(ln.strip()) > 8
                    and text.count(ln) == 1)
        return {"search": line, "replace": line + " ", "fault_type": "logic_error",
                "description": "made up"}

    llm = ScriptedLLM({"break": [invent]})
    host = FakeHost(ws, plan=[False] * 3)
    result = await _breaker(ws, vault, host, llm).run("r1", allow_llm=True)
    assert result.attempts == 1
    record = vault._load("r1")
    assert record["method"] == "llm" and record["fault_type"] == "logic_error"


async def test_unavailable_model_falls_back_to_mutations(ws: Workspace, vault: Vault) -> None:
    llm = ScriptedLLM({"break": [ModelUnavailable("no key")]})
    host = FakeHost(ws, plan=[False] * 3)
    await _breaker(ws, vault, host, llm).run("r1", allow_llm=True)
    assert vault._load("r1")["method"] == "mutation"


async def test_invalid_llm_search_falls_back(ws: Workspace, vault: Vault) -> None:
    llm = ScriptedLLM({"break": [{"search": "not in the file at all", "replace": "x",
                                  "fault_type": "off_by_one", "description": "d"}]})
    host = FakeHost(ws, plan=[False] * 3)
    await _breaker(ws, vault, host, llm).run("r1", allow_llm=True)
    assert vault._load("r1")["method"] == "mutation"


async def test_allow_llm_false_never_calls_the_model(ws: Workspace, vault: Vault) -> None:
    llm = ScriptedLLM({})
    host = FakeHost(ws, plan=[False] * 3)
    await _breaker(ws, vault, host, llm).run("r1", allow_llm=False)
    assert llm.calls == []


async def test_a_break_job_makes_at_most_one_model_call(ws: Workspace, vault: Vault) -> None:
    # Every proposal is rejected by the probe, so the job retries to the limit;
    # the model is still asked only once. A second call would fail the test
    # loudly (ScriptedLLM has one reply).
    llm = ScriptedLLM({"break": [{"search": "not in the file", "replace": "x",
                                  "fault_type": "off_by_one", "description": "d"}]})
    host = FakeHost(ws, plan=[True] * 100)
    with pytest.raises(BreakFailed):
        await _breaker(ws, vault, host, llm).run("r1", allow_llm=True)
    assert len(host.rebuilt) == MAX_ATTEMPTS
    assert len(llm.calls) == 1


def test_breaker_model_has_no_retries_or_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    from aegis.testbed.__main__ import breaker_llm

    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    assert breaker_llm() is None
    monkeypatch.setenv("GEMINI_API_KEY", "test-key-not-real")
    monkeypatch.delenv("AEGIS_GEMINI_MODEL", raising=False)
    llm = breaker_llm()
    assert llm is not None and llm.model_name == "gemini-3.5-flash-lite"
    assert vars(llm)["_max_retries"] == 0
    assert vars(llm)["_models"] == ["gemini-3.5-flash-lite"]
