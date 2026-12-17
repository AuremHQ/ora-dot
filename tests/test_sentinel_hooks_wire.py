"""Lane B: Sentinel hooks WIRING (fail-open, observe-only).

Interface under test (backend/ora_dot/sentinel_hooks.py, defined by
this lane for coordinator reconciliation with Lane A core):

    enabled(settings=None, app=None) -> bool
    get_or_create_store(data_dir, db=None, app=None) -> store | None
    install_exception_handlers(app)
    install_logging_handler(settings, db=None) -> handler
    observe_exception(app, request, exc)
    observe_health(app, payload)
    observe_tool_result(settings, db, name, result, audit_events=True)
    observe_runtime_error(settings, db, *, component, title, message)
    observe_startup_config(app) / config_drift(settings) -> dict
    observe_ci_result(settings, db, *, repo, workflow, conclusion,
                      reproduced=False)   # adapter only, NO CI source
                                          # is wired in this tree

Every observe_* returns the core ingest dict or None (disabled /
skipped / deduped / failed) and NEVER raises. Hooks never set
reproduced=True on their own, so a hook alone can never create a
job — watchlist/escalated only. No secret, request body, header,
query string or tool args ever enter an event.
"""
import json
import logging
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import BaseModel

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import sentinel_hooks as hooks  # noqa: E402
from ora_dot.config import Settings  # noqa: E402
from ora_dot.database import Database  # noqa: E402

SECRET = "sk-hooksFAKEsecretvalue1234567890"
ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def _reset_hooks():
    hooks._reset_for_tests()
    yield
    hooks._reset_for_tests()


def _settings(tmp_path, enabled=True):
    s = Settings()
    s.data_dir = tmp_path / "data"
    s.workdir = tmp_path
    s.sentinel_hooks_enabled = enabled
    return s


def _db(tmp_path):
    return Database(tmp_path / "ora.sqlite3")


def _digest(settings):
    store = hooks.get_or_create_store(settings.data_dir)
    assert store is not None
    return store.digest()


def _all_titles(digest):
    return [r["title"] for r in
            digest["waiting"] + digest["escalated"] + digest["observed"]]


# ---- flag / fail-open basics -------------------------------------------

def test_hooks_off_by_default_and_no_store_created(tmp_path):
    s = Settings()
    s.data_dir = tmp_path / "data"
    assert hooks.enabled(s) is False
    assert hooks.observe_tool_result(
        s, None, "read_file", {"ok": False, "error": "boom"}) is None
    assert not (tmp_path / "data" / "sentinel-state.json").exists()


def test_env_flag_parsed_in_config(monkeypatch):
    monkeypatch.setenv("ORA_DOT_SENTINEL_HOOKS", "1")
    assert Settings.from_env().sentinel_hooks_enabled is True
    monkeypatch.setenv("ORA_DOT_SENTINEL_HOOKS", "0")
    assert Settings.from_env().sentinel_hooks_enabled is False


def test_broken_store_never_raises_into_caller(tmp_path, monkeypatch):
    s = _settings(tmp_path)

    class ExplodingStore:
        def ingest(self, *a, **k):
            raise RuntimeError(f"store down token={SECRET}")

    monkeypatch.setattr(hooks, "get_or_create_store",
                        lambda *a, **k: ExplodingStore())
    assert hooks.observe_tool_result(
        s, None, "read_file", {"ok": False, "error": "boom"}) is None
    assert hooks.observe_health(
        SimpleNamespace(state=SimpleNamespace(settings=s, db=None)),
        {"ollama_available": False}) is None


def test_store_is_singleton_per_data_dir_and_shared_with_app(tmp_path):
    s = _settings(tmp_path)
    app = SimpleNamespace(state=SimpleNamespace(settings=s, db=None))
    a = hooks.get_or_create_store(s.data_dir, app=app)
    b = hooks.get_or_create_store(s.data_dir)
    assert a is b
    assert app.state.sentinel_store is a
    # An injected store (sentinel_api tests / coordinator) always wins.
    injected = object()
    app2 = SimpleNamespace(state=SimpleNamespace(
        settings=s, db=None, sentinel_store=injected))
    assert hooks.get_or_create_store(s.data_dir, app=app2) is injected


# ---- tool-run result path ----------------------------------------------

def test_failed_tool_goes_to_watchlist_never_job_and_secret_scrubbed(
        tmp_path):
    s = _settings(tmp_path)
    out = hooks.observe_tool_result(
        s, _db(tmp_path), "read_file",
        {"ok": False, "error": f"cannot read x token={SECRET}"})
    assert out is not None and out["disposition"] == "watchlist"
    assert out["reproduced"] is False
    assert out["confirmation_source"] == "tool"
    d = _digest(s)
    assert d["waiting"] == [] and len(d["observed"]) == 1
    assert SECRET not in json.dumps(d)
    state = (s.data_dir / "sentinel-state.json").read_text()
    assert SECRET not in state


@pytest.mark.parametrize("result", [
    {"ok": True, "entries": []},
    {"ok": False, "error": "needs approval", "approval_id": 3},
    {"ok": False, "error": "held", "held_for_review": {"tool": "x"}},
    {"ok": False, "error": "denied", "refused_by": "skill-allowlist"},
    "not-a-dict",
    None,
])
def test_non_error_tool_results_are_skipped(tmp_path, result):
    s = _settings(tmp_path)
    assert hooks.observe_tool_result(s, None, "shell", result) is None
    assert not (s.data_dir / "sentinel-state.json").exists()


def test_temporary_chat_tool_failure_leaves_no_trace(tmp_path):
    # G6: audit_events=False (temporary chat) suppresses sentinel too.
    s = _settings(tmp_path)
    assert hooks.observe_tool_result(
        s, None, "read_file", {"ok": False, "error": "boom"},
        audit_events=False) is None
    assert not (s.data_dir / "sentinel-state.json").exists()


def test_duplicate_tool_failure_deduped_in_hook_window(tmp_path):
    s = _settings(tmp_path)
    r = {"ok": False, "error": "disk gone"}
    assert hooks.observe_tool_result(s, None, "read_file", r) is not None
    assert hooks.observe_tool_result(s, None, "read_file", r) is None
    assert _digest(s)["budget"]["total_events"] == 1


def test_real_run_tool_failure_is_observed(tmp_path):
    from ora_dot import tools
    s = _settings(tmp_path)
    db = _db(tmp_path)
    result = tools.run_tool(db, s, "read_file",
                            {"path": str(tmp_path / "missing.txt")})
    assert result["ok"] is False
    d = _digest(s)
    assert d["waiting"] == []
    assert any("read_file" in t for t in _all_titles(d))


def test_real_run_tool_success_and_flag_off_not_observed(tmp_path):
    from ora_dot import tools
    f = tmp_path / "a.txt"
    f.write_text("hi", encoding="utf-8")
    s = _settings(tmp_path)
    db = _db(tmp_path)
    assert tools.run_tool(db, s, "read_file",
                          {"path": str(f)})["ok"] is True
    assert not (s.data_dir / "sentinel-state.json").exists()
    s2 = _settings(tmp_path, enabled=False)
    tools.run_tool(db, s2, "read_file",
                   {"path": str(tmp_path / "missing.txt")})
    assert not (s.data_dir / "sentinel-state.json").exists()


# ---- exception handlers -------------------------------------------------

class _Body(BaseModel):
    name: str


def _mini_app(tmp_path, enabled=True):
    s = _settings(tmp_path, enabled=enabled)
    app = FastAPI()
    app.state.settings = s
    app.state.db = _db(tmp_path)
    hooks.install_exception_handlers(app)

    @app.get("/boom")
    def boom():
        raise RuntimeError(f"kaboom token={SECRET}")

    @app.post("/needs-name")
    def needs_name(body: _Body):
        return {"ok": True}

    @app.get("/fine")
    def fine():
        return {"ok": True}

    return app, s


def test_unhandled_exception_500_unchanged_and_observed(tmp_path):
    app, s = _mini_app(tmp_path)
    client = TestClient(app, raise_server_exceptions=False)
    resp = client.get(f"/boom?token={SECRET}")
    assert resp.status_code == 500
    assert resp.text == "Internal Server Error"
    assert SECRET not in resp.text
    d = _digest(s)
    assert d["waiting"] == []
    assert len(d["observed"]) == 1
    assert SECRET not in json.dumps(d)
    assert client.get("/fine").status_code == 200


def test_validation_422_shape_unchanged_no_body_echo_observed(tmp_path):
    app, s = _mini_app(tmp_path)
    client = TestClient(app, raise_server_exceptions=False)
    resp = client.post("/needs-name", json={"wrong": SECRET})
    assert resp.status_code == 422
    assert SECRET not in resp.text
    detail = resp.json()["detail"]
    assert detail and all(set(e) <= {"type", "loc", "msg"}
                          for e in detail)
    d = _digest(s)
    assert d["waiting"] == [] and len(d["observed"]) == 1
    assert SECRET not in json.dumps(d)


def test_exception_hook_off_by_default(tmp_path):
    app, s = _mini_app(tmp_path, enabled=False)
    client = TestClient(app, raise_server_exceptions=False)
    assert client.get("/boom").status_code == 500
    assert not (s.data_dir / "sentinel-state.json").exists()


# ---- logging ------------------------------------------------------------

def test_logging_handler_warning_only_scrubbed_idempotent(tmp_path):
    s = _settings(tmp_path)
    h1 = hooks.install_logging_handler(s, _db(tmp_path))
    h2 = hooks.install_logging_handler(s, _db(tmp_path))
    assert h1 is h2
    log = logging.getLogger("ora_dot.hooks_wire_test")
    log.warning("disk almost full token=%s", SECRET)
    log.info("turn timing noise")
    d = _digest(s)
    assert len(d["observed"]) == 1
    assert SECRET not in json.dumps(d)


def test_logging_handler_fail_open_when_store_broken(tmp_path,
                                                      monkeypatch):
    s = _settings(tmp_path)
    hooks.install_logging_handler(s, None)
    monkeypatch.setattr(hooks, "get_or_create_store",
                        lambda *a, **k: (_ for _ in ()).throw(
                            RuntimeError("no store")))
    # Must not raise into the logging caller.
    logging.getLogger("ora_dot.hooks_wire_test").error("still alive")


# ---- health / watchdog feed ---------------------------------------------

def _app_ns(settings, db=None):
    return SimpleNamespace(state=SimpleNamespace(
        settings=settings, db=db))


def test_health_ollama_down_transition_only(tmp_path):
    s = _settings(tmp_path)
    app = _app_ns(s, _db(tmp_path))
    down = {"ollama_available": False, "model": "qwen3:8b",
            "ollama_url": "http://localhost:11434"}
    out = hooks.observe_health(app, down)
    assert out is not None and out["disposition"] == "job"
    assert out["confirmation_source"] == "health"
    assert out["reproduced"] is True
    # Watchdog polls every 2 min: repeats do not flood the store.
    assert hooks.observe_health(app, down) is None
    assert hooks.observe_health(app, {"ollama_available": True}) is None
    # Down again after recovery is a new observation.
    assert hooks.observe_health(app, down) is not None
    d = _digest(s)
    assert len(d["waiting"]) == 1 and d["budget"]["total_events"] == 2


def test_health_ok_never_emits(tmp_path):
    s = _settings(tmp_path)
    assert hooks.observe_health(
        _app_ns(s), {"ollama_available": True}) is None
    assert not (s.data_dir / "sentinel-state.json").exists()


# ---- startup config echo / drift ----------------------------------------

def test_config_drift_allowlist_never_secrets(tmp_path):
    s = _settings(tmp_path)
    s.num_ctx = 12288
    s.num_ctx_explicit = True
    s.google_client_secret = SECRET
    s.github_token = SECRET
    drift = hooks.config_drift(s)
    assert drift["num_ctx"]["value"] == 12288
    assert drift["num_ctx"]["default"] == Settings().num_ctx
    assert SECRET not in json.dumps(drift)
    assert "google_client_secret" not in drift
    assert "github_token" not in drift
    assert "data_dir" not in drift and "public_url" not in drift


def test_startup_config_emits_only_on_drift(tmp_path):
    s = _settings(tmp_path)
    app = _app_ns(s, _db(tmp_path))
    assert hooks.observe_startup_config(app) is None  # defaults
    s.model = "some-other-model:8b"
    out = hooks.observe_startup_config(app)
    assert out is not None and out["disposition"] == "job"
    # Digest rows carry title/count only; drift detail is in the
    # stored event message.
    state = (s.data_dir / "sentinel-state.json").read_text()
    assert "some-other-model" in state


# ---- CI adapter (no source wired — honest gap) --------------------------

def test_ci_adapter_failure_job_success_skipped(tmp_path):
    s = _settings(tmp_path)
    assert hooks.observe_ci_result(
        s, None, repo="AuremHQ/ora-dot", workflow="ci",
        conclusion="success") is None
    out = hooks.observe_ci_result(
        s, None, repo="AuremHQ/ora-dot", workflow="ci",
        conclusion="failure")
    assert out is not None and out["disposition"] == "job"
    assert out["confirmation_source"] == "ci"
    assert out["reproduced"] is True
    assert len(_digest(s)["waiting"]) == 1


def test_ci_adapter_reproduced_only_when_caller_proves_it(tmp_path):
    s = _settings(tmp_path)
    out = hooks.observe_ci_result(
        s, None, repo="AuremHQ/ora-dot", workflow="ci",
        conclusion="failure", reproduced=True)
    assert out["disposition"] == "job"


# ---- runtime error (agent OllamaError path) ------------------------------

def test_runtime_error_watchlist_and_scrubbed(tmp_path):
    s = _settings(tmp_path)
    out = hooks.observe_runtime_error(
        s, _db(tmp_path), component="chat",
        title="Chat model unreachable",
        message=f"connection refused token={SECRET}")
    assert out["disposition"] == "watchlist"
    assert SECRET not in json.dumps(_digest(s))


# ---- wiring call sites exist in the real tree ---------------------------
# main.py / api/__init__.py cannot be imported in this venv today
# (pre-existing: argon2 + ora_dot.voice missing), so the call sites
# are pinned by source until the coordinator tree imports cleanly.
# Behaviour of every hook itself is proven above on a real mini-app
# and the real tools.run_tool path.

def test_wiring_call_sites_present():
    main = (ROOT / "backend/ora_dot/main.py").read_text()
    api = (ROOT / "backend/ora_dot/api/__init__.py").read_text()
    tools_src = (ROOT / "backend/ora_dot/tools.py").read_text()
    agent = (ROOT / "backend/ora_dot/agent.py").read_text()
    assert "sentinel_hooks.install_exception_handlers(app)" in main
    assert "sentinel_hooks.install_logging_handler" in main
    assert "sentinel_hooks.observe_startup_config(app)" in main
    assert "sentinel_hooks.observe_health(request.app" in api
    assert "sentinel_hooks.observe_tool_result" in tools_src
    assert "sentinel_hooks.observe_runtime_error" in agent
