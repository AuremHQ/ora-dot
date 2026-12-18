"""Sentinel S1 caller lane — who actually invokes the producer.

Chain: waiting job -> caller tick (single-flight, flag/paused
gates) -> run_sentinel_once (claim/model/RED/GREEN/draft) ->
result. Plus owner-only POST /api/sentinel/run-once and the
background loop. Mock model + mock GitHub only; draft only.
"""

import asyncio
import json
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot.config import Settings
from ora_dot.sentinel import SentinelStore
from ora_dot.sentinel_caller import (
    SentinelCaller,
    build_caller,
    start_sentinel_caller_loop,
    stop_sentinel_caller_loop,
)
from ora_dot.sentinel_fix import SentinelFixer
from ora_dot.sentinel_github import SentinelGitHub
from ora_dot.sentinel_producer import ModelProducer

BUG = {"kind": "error", "component": "calc", "title": "calc add wrong",
       "message": "ValueError: add(2,3) gave -1 in calc.py line 2"}
GOOD = json.dumps({
    "diagnosis": "add subtracts instead of adding",
    "test_path": "tests/test_calc.py",
    "edits": [{"path": "calc.py", "old": "return a - b",
               "new": "return a + b"}],
})


class FakeModel:
    def __init__(self, replies):
        self.replies = list(replies)
        self.calls = []

    def chat(self, messages, tools=None, model=None):
        self.calls.append(messages)
        return {"role": "assistant",
                "content": self.replies.pop(0) if self.replies else ""}


class FakeGitHubTransport:
    def __init__(self):
        self.calls = []

    def request(self, method, url, headers, payload=None):
        self.calls.append((method, url, payload))
        if "/pulls?head=" in url:
            return 200, []
        if url.endswith("/branches/main"):
            return 200, {"commit": {"sha": "a" * 40, "commit": {
                "tree": {"sha": "b" * 40}}}}
        if "/git/ref/heads/" in url and method == "GET":
            return 404, {"message": "Not Found"}
        if url.endswith("/git/refs"):
            return 201, {"object": {"sha": "a" * 40}}
        if url.endswith("/git/blobs"):
            return 201, {"sha": "d" * 40}
        if url.endswith("/git/trees"):
            return 201, {"sha": "e" * 40}
        if url.endswith("/git/commits"):
            return 201, {"sha": "c" * 40}
        if "/git/refs/heads/" in url:
            return 200, {"object": {"sha": "c" * 40}}
        if url.endswith("/pulls"):
            assert payload["draft"] is True
            return 201, {"number": 777, "draft": True, "state": "open",
                         "html_url": "https://example.invalid/pull/777"}
        return 404, {"message": "Not Found"}


def _setup(tmp_path, events=(BUG,)):
    data = tmp_path / "data"
    store = SentinelStore(data)
    for event in events:
        store.ingest(event, reproduced=True, confirmation_source="test")
    repo = tmp_path / "repo"
    (repo / "tests").mkdir(parents=True)
    (repo / "calc.py").write_text("def add(a, b):\n    return a - b\n")
    (repo / "tests" / "test_calc.py").write_text(
        "import sys\nfrom pathlib import Path\n"
        "sys.path.insert(0, str(Path(__file__).parents[1]))\n"
        "import calc\n\n\ndef test_add():\n"
        "    assert calc.add(2, 3) == 5\n")
    return data, repo


def _caller(data, repo, model, transport=None, **kw):
    github = (SentinelGitHub(transport=transport, token="fake-token")
              if transport is not None else None)
    return SentinelCaller(fixer=SentinelFixer(data, repo),
                          producer=ModelProducer(model),
                          github_client=github, **kw)


def _records(data):
    state = json.loads((data / "sentinel-state.json").read_text())
    return list(state["records"].values())


def test_tick_waiting_job_to_draft_pr_end_to_end(tmp_path):
    data, repo = _setup(tmp_path)
    model, transport = FakeModel([GOOD]), FakeGitHubTransport()
    r = _caller(data, repo, model, transport).tick()
    assert r["status"] == "draft_ready", r
    assert r["draft_pr"]["ok"] is True and r["draft_pr"]["draft"] is True
    assert r["draft_pr"]["merged"] is False
    assert not any("/merge" in u for _, u, _ in transport.calls)
    # original tree untouched; job no longer waiting
    assert "return a - b" in (repo / "calc.py").read_text()
    assert _records(data)[0]["status"] == "draft_ready"


def test_digest_text_counts_draft_after_fix(tmp_path):
    # Teji ko "Fixed 0" dikha tha jab fix lane hi nahi tha; draft
    # banne ke baad digest wahi purani line nahi bol sakta.
    data, repo = _setup(tmp_path)
    r = _caller(data, repo, FakeModel([GOOD]),
                FakeGitHubTransport()).tick()
    assert r["status"] == "draft_ready", r
    digest = SentinelStore(data).digest()
    assert "Fixed: 1" in digest["text"], digest["text"]
    assert digest["budget"]["draft_ready"] == 1
    assert digest["budget"]["observe_only"] is False


def test_tick_no_job_model_untouched(tmp_path):
    data, repo = _setup(tmp_path, events=())
    model = FakeModel([GOOD])
    r = _caller(data, repo, model).tick()
    assert r["status"] == "no_job" and model.calls == []


def test_tick_paused_claims_nothing(tmp_path):
    data, repo = _setup(tmp_path)
    SentinelStore(data).pause()
    model = FakeModel([GOOD])
    r = _caller(data, repo, model).tick()
    assert r["status"] == "paused", r
    assert model.calls == []
    assert _records(data)[0].get("attempts", 0) == 0


def test_auto_tick_disabled_by_default_manual_still_runs(tmp_path):
    data, repo = _setup(tmp_path)
    model = FakeModel([GOOD])
    caller = _caller(data, repo, model, enabled=False)
    r = caller.tick(trigger="auto")
    assert r["status"] == "disabled" and model.calls == []
    assert _records(data)[0].get("attempts", 0) == 0
    # owner manual trigger is the approval: runs even with flag off
    r2 = caller.tick(trigger="manual")
    assert r2["status"] == "draft_ready", r2


def test_tick_single_flight_concurrent_is_busy(tmp_path):
    started, release = threading.Event(), threading.Event()
    calls = []

    def slow_runner(fixer, producer, github_client=None,
                    worker_id="x"):
        calls.append(worker_id)
        started.set()
        release.wait(10)
        return {"status": "draft_ready", "fingerprint": "fp-1"}

    caller = SentinelCaller(fixer=object(), producer=object(),
                            runner=slow_runner)
    out = {}
    t = threading.Thread(target=lambda: out.update(caller.tick()))
    t.start()
    assert started.wait(10)
    assert caller.tick()["status"] == "busy"
    release.set()
    t.join(10)
    assert out["status"] == "draft_ready" and len(calls) == 1


def test_tick_runner_error_never_raises_and_scrubs_secret(tmp_path):
    secret = "sk-callerFAKE0123456789abcdef"

    def boom(fixer, producer, github_client=None, worker_id="x"):
        raise RuntimeError(f"model down, key={secret}")

    caller = SentinelCaller(fixer=object(), producer=object(),
                            runner=boom)
    r = caller.tick()
    assert r["status"] == "error"
    assert secret not in json.dumps(r)


def test_sweep_processes_each_job_once_and_stops(tmp_path):
    bug2 = dict(BUG, title="calc mul wrong",
                message="ValueError: mul gave -1 in calc.py line 2")
    data, repo = _setup(tmp_path, events=(BUG, bug2))
    model = FakeModel([GOOD, GOOD])
    transport = FakeGitHubTransport()
    r = _caller(data, repo, model, transport).sweep()
    assert r["processed"] == 2, r
    assert [x["status"] for x in r["results"]] == ["draft_ready"] * 2
    assert len(model.calls) == 2


def test_sweep_retryable_job_not_reburned_same_sweep(tmp_path):
    data, repo = _setup(tmp_path)
    # G2 corrective retry: pehli shape refusal par producer ek
    # baar exact error bhej kar dobara mangta hai; dono refuse
    # hon tab attempt 1 burn hota hai, sweep attempt 2 nahi
    # jalata aur GOOD agle attempt ke liye bacha rehta hai.
    model = FakeModel(["not json", "still not json", GOOD])
    r = _caller(data, repo, model).sweep()
    assert r["processed"] == 1, r
    assert r["results"][0]["status"] == "waiting"
    assert _records(data)[0]["attempts"] == 1  # attempt 2 not burned
    assert len(model.calls) == 2  # 1 proposal + 1 corrective retry


def test_sweep_cap_bounds_work(tmp_path):
    results = iter([
        {"status": "draft_ready", "fingerprint": f"fp-{i}"}
        for i in range(10)])
    caller = SentinelCaller(
        fixer=object(), producer=object(),
        runner=lambda *a, **k: next(results))
    r = caller.sweep(max_jobs=3)
    assert r["processed"] == 3 and r["capped"] is True


def test_config_flag_default_off_env_on(monkeypatch):
    monkeypatch.delenv("ORA_DOT_SENTINEL_AUTOFIX", raising=False)
    s = Settings.from_env()
    assert s.sentinel_autofix_enabled is False
    monkeypatch.setenv("ORA_DOT_SENTINEL_AUTOFIX", "1")
    monkeypatch.setenv("ORA_DOT_SENTINEL_AUTOFIX_POLL_SECONDS", "30")
    s = Settings.from_env()
    assert s.sentinel_autofix_enabled is True
    assert s.sentinel_autofix_poll_seconds == 30
    monkeypatch.setenv("ORA_DOT_SENTINEL_AUTOFIX_POLL_SECONDS", "1")
    assert Settings.from_env().sentinel_autofix_poll_seconds >= 10


def test_build_caller_wires_real_parts(tmp_path):
    settings = Settings(data_dir=tmp_path / "data")
    caller = build_caller(settings, db=None)
    assert caller.fixer.data_dir == tmp_path / "data"
    assert (caller.fixer.repo_root / "backend" / "ora_dot"
            / "sentinel_caller.py").exists()
    assert isinstance(caller.producer, ModelProducer)
    assert isinstance(caller.github_client, SentinelGitHub)
    assert caller.enabled is False


def test_loop_single_task_and_stop(tmp_path):
    ticks = []

    class FakeCaller:
        enabled = True

        def sweep(self, trigger="auto"):
            ticks.append(trigger)
            return {"processed": 0, "results": []}

    app = SimpleNamespace(state=SimpleNamespace(
        sentinel_caller=FakeCaller()))

    async def run():
        t1 = start_sentinel_caller_loop(app, poll_seconds=0.01)
        t2 = start_sentinel_caller_loop(app, poll_seconds=0.01)
        assert t1 is t2  # one loop per process, never a duplicate
        await asyncio.sleep(0.05)
        stop_sentinel_caller_loop(t1)
        await asyncio.sleep(0.02)
        assert t1.done()

    asyncio.run(run())
    assert ticks and set(ticks) == {"auto"}


# -- owner API -------------------------------------------------------

def _api_client(tmp_path, caller):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from ora_dot import sentinel_api
    from ora_dot.access import DeviceAuthMiddleware
    from ora_dot.database import Database

    class FakeAuthV2:
        def verify_session(self, token):
            if token == "member-session":
                return {"id": 7, "role": "member", "name": "Member"}
            if token == "owner-session":
                return {"id": 1, "role": "owner", "name": "Owner"}
            return None

    app = FastAPI()
    app.state.settings = SimpleNamespace(
        port=8898, public_url="", data_dir=tmp_path)
    app.state.db = Database(tmp_path / "ora.sqlite3")
    app.state.auth_v2 = FakeAuthV2()
    app.state.sentinel_caller = caller
    app.add_middleware(DeviceAuthMiddleware)
    app.include_router(sentinel_api.sentinel_router)
    return TestClient(app, raise_server_exceptions=False)


def test_api_run_once_owner_only_and_scrubbed(tmp_path):
    secret = "sk-callerFAKE0123456789abcdef"

    class FakeCaller:
        def tick(self, trigger="manual"):
            return {"status": "draft_ready", "note": f"key={secret}"}

    client = _api_client(tmp_path, FakeCaller())

    def as_role(role):
        client.cookies.clear()
        client.cookies.set("od_user_session", f"{role}-session")
        client.cookies.set("od_csrf", "csrf-1")
        return {"host": "localhost",
                "origin": "http://localhost:8898",
                "x-csrf-token": "csrf-1"}

    r = client.post("/api/sentinel/run-once", headers=as_role("owner"))
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "draft_ready"
    assert secret not in r.text
    r = client.post("/api/sentinel/run-once", headers=as_role("member"))
    assert r.status_code == 404


def test_sweep_stops_on_deferred_without_burning_jobs():
    # Idle/residency gate deferred bole to sweep wahin ruke:
    # agla job bhi wahi queue/residency dekhega, attempt burn
    # karne ka koi fayda nahi.
    calls = []

    def runner(fixer, producer, github_client=None, worker_id=None):
        calls.append(worker_id)
        return {"status": "deferred", "reason": "queue busy",
                "draft_pr": None}

    caller = SentinelCaller(fixer=None, producer=None, runner=runner)
    r = caller.sweep()
    assert r["stopped"] == "deferred", r
    assert r["processed"] == 0
    assert len(calls) == 1


def test_get_or_create_caller_wires_chat_queue_busy_check():
    # Production wiring: app.state.runs.any_running() hi chat
    # queue-busy signal hai; caller ke producer gate tak pahunche.
    from ora_dot.sentinel_caller import get_or_create_caller

    producer = ModelProducer(FakeModel([]))
    caller = SentinelCaller(fixer=None, producer=producer)
    app = SimpleNamespace(state=SimpleNamespace(
        sentinel_caller=caller,
        runs=SimpleNamespace(any_running=lambda: True)))
    got = get_or_create_caller(app)
    assert got is caller
    assert producer.busy_check is not None
    assert producer.busy_check() is True
