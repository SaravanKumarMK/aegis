from __future__ import annotations

import base64
import json
from pathlib import Path

import httpx
import pytest
import respx
from api.fakes import FakeRepo

from aegis.adapters.gcp.auth import TOKEN_URL, MetadataTokenProvider
from aegis.adapters.gcp.secrets import GcpSecrets
from aegis.adapters.gcp.tasks import GcpTasksDispatcher
from aegis.adapters.local.dispatcher import LocalDispatcher
from aegis.adapters.local.secrets import LocalSecrets
from aegis.core.errors import ConfigError, ExternalServiceError
from aegis.core.signing import Keyring, Verifier

SECRET = "s" * 40
KR = Keyring.parse(f"k1:{SECRET}")
TASKS = "https://cloudtasks.googleapis.com/v2/projects/p/locations/us-central1/queues/q/tasks"


class StaticTokens:
    async def token(self) -> str:
        return "ya29.test-token"


def gcp(repo: FakeRepo, client: httpx.AsyncClient) -> GcpTasksDispatcher:
    return GcpTasksDispatcher(repo, project="p", region="us-central1", queue="q",  # type: ignore[arg-type]
                              runner_job="aegis-runner", service_account="run@p.iam",
                              tokens=StaticTokens(), client=client)


@respx.mock
async def test_gcp_dispatcher_creates_a_task_that_runs_the_job() -> None:
    route = respx.post(TASKS).mock(return_value=httpx.Response(200, json={}))
    repo = FakeRepo()
    async with httpx.AsyncClient() as client:
        job_id = await gcp(repo, client).dispatch("investigate", {"run_id": "run_1"})
    assert repo.jobs[job_id]["payload"] == {"run_id": "run_1"}
    req = route.calls[0].request
    assert req.headers["Authorization"] == "Bearer ya29.test-token"
    task = json.loads(req.content)["task"]
    http = task["httpRequest"]
    assert task["name"].endswith(f"/queues/q/tasks/{job_id}")
    assert http["url"] == ("https://run.googleapis.com/v2/projects/p/locations/us-central1"
                           "/jobs/aegis-runner:run")
    assert http["httpMethod"] == "POST"
    assert http["oauthToken"] == {"serviceAccountEmail": "run@p.iam",
                                  "scope": "https://www.googleapis.com/auth/cloud-platform"}
    body = json.loads(base64.b64decode(http["body"]))
    assert body == {"overrides": {"containerOverrides": [
        {"env": [{"name": "AEGIS_JOB_ID", "value": job_id}]}]}}


@respx.mock
async def test_gcp_dispatcher_never_sends_the_signing_secret(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AEGIS_SIGNING_KEYS", f"k1:{SECRET}")
    monkeypatch.setenv("GEMINI_API_KEY", "AIza-secret-value")
    route = respx.post(TASKS).mock(return_value=httpx.Response(200, json={}))
    async with httpx.AsyncClient() as client:
        await gcp(FakeRepo(), client).dispatch("apply", {"run_id": "run_1"})
    sent = route.calls[0].request.content.decode()
    decoded = base64.b64decode(json.loads(sent)["task"]["httpRequest"]["body"]).decode()
    for text in (sent, decoded):
        assert SECRET not in text and "AIza-secret-value" not in text
        assert "run_1" not in text  # payload stays in Postgres


@respx.mock
async def test_gcp_dispatcher_treats_already_exists_as_success_and_retries_5xx() -> None:
    route = respx.post(TASKS).mock(side_effect=[httpx.Response(503), httpx.Response(409)])
    async with httpx.AsyncClient() as client:
        await gcp(FakeRepo(), client).dispatch("apply", {})
    assert route.call_count == 2


@respx.mock
async def test_gcp_dispatch_failure_fails_the_job_row_and_raises() -> None:
    respx.post(TASKS).mock(return_value=httpx.Response(400))
    repo = FakeRepo()
    async with httpx.AsyncClient() as client:
        with pytest.raises(ExternalServiceError):
            await gcp(repo, client).dispatch("apply", {})
    (job,) = repo.jobs.values()
    assert job["status"] == "failed"


@respx.mock
async def test_metadata_token_uses_the_flavor_header_and_caches() -> None:
    route = respx.get(TOKEN_URL).mock(return_value=httpx.Response(
        200, json={"access_token": "ya29.x", "expires_in": 3599, "token_type": "Bearer"}))
    async with httpx.AsyncClient() as client:
        tokens = MetadataTokenProvider(client)
        assert await tokens.token() == "ya29.x" and await tokens.token() == "ya29.x"
    assert route.call_count == 1
    assert route.calls[0].request.headers["Metadata-Flavor"] == "Google"


@respx.mock
async def test_secret_manager_reads_the_bundle() -> None:
    bundle = {"AEGIS_SIGNING_KEYS": f"k1:{SECRET}", "GEMINI_API_KEY": "AIza-x"}
    url = ("https://secretmanager.googleapis.com/v1/projects/p/secrets/aegis/versions/"
           "latest:access")
    route = respx.get(url).mock(return_value=httpx.Response(200, json={
        "name": "x", "payload": {"data": base64.b64encode(json.dumps(bundle).encode()).decode()}}))
    async with httpx.AsyncClient() as client:
        got = await GcpSecrets(project="p", secret_name="aegis", tokens=StaticTokens(),
                               client=client).load()
    assert got == bundle
    assert route.calls[0].request.headers["Authorization"] == "Bearer ya29.test-token"

    route.mock(return_value=httpx.Response(200, json={"payload": {"data": "bm90IGpzb24="}}))
    async with httpx.AsyncClient() as client:
        with pytest.raises(ConfigError):
            await GcpSecrets(project="p", secret_name="aegis", tokens=StaticTokens(),
                             client=client).load()


@respx.mock
async def test_local_dispatcher_inserts_then_posts_a_signed_wakeup() -> None:
    def runner(request: httpx.Request) -> httpx.Response:
        Verifier(KR).verify("POST", request.url.path, dict(request.headers), request.content)
        return httpx.Response(202, json={"accepted": True})

    route = respx.post(url__regex=r"http://runner:8001/jobs/job_.*").mock(side_effect=runner)
    repo = FakeRepo()
    job_id = await LocalDispatcher(repo, "http://runner:8001", KR).dispatch(  # type: ignore[arg-type]
        "reset", {"session_id": "ses_1"})
    assert route.call_count == 1 and repo.jobs[job_id]["status"] == "queued"


@respx.mock
async def test_local_dispatch_survives_a_down_runner() -> None:
    respx.post(url__regex=r"http://runner:8001/.*").mock(side_effect=httpx.ConnectError("down"))
    repo = FakeRepo()
    job_id = await LocalDispatcher(repo, "http://runner:8001", KR).dispatch(  # type: ignore[arg-type]
        "reset", {})
    assert repo.jobs[job_id]["status"] == "queued"  # the runner's sweep will take it


async def test_local_secrets_merge_env_and_file(tmp_path: Path,
                                                monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AEGIS_SIGNING_KEYS", "from-env")
    path = tmp_path / "secrets.json"
    path.write_text(json.dumps({"GEMINI_API_KEY": "from-file"}), encoding="utf-8")
    got = await LocalSecrets(str(path)).load()
    assert got["AEGIS_SIGNING_KEYS"] == "from-env" and got["GEMINI_API_KEY"] == "from-file"
    path.write_text("[]", encoding="utf-8")
    with pytest.raises(ConfigError):
        await LocalSecrets(str(path)).load()
