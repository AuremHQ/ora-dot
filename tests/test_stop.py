"""P1 acceptance tests — per-run Stop + real progress stages.

Every test runs against the real HTTP API (TestClient) and the real
agent loop. The model is either a fake adapter or a fake Ollama HTTP
server that delays its reply and records the exact moment the client
disconnects — that is the honest evidence the upstream generation was
actually stopped, since Ollama exposes no "list active generations"
endpoint.

The P0 two-proposal fixture is reused: Northline $48,000 / 6 weeks,
Bluepeak $52,500 / 4 weeks.
"""

import asyncio
import json
import select
import socket
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import agent, audit, documents, skills
from ora_dot.config import Settings
from ora_dot.database import Database
from ora_dot.models import OllamaAdapter

COMPARE_QUESTION = (
    "Compare the Northline and Bluepeak proposals: price, timeline, "
    "and what each one excludes. Which one costs less and which one "
    "finishes sooner?"
)

NORTHLINE = (
    "Northline proposal: price $48,000, timeline 6 weeks. "
    "Excludes data migration and training."
)
BLUEPEAK = (
    "Bluepeak proposal: price $52,500, timeline 4 weeks. "
    "Excludes licences and support after 30 days."
)


# --- fake Ollama ---------------------------------------------------------
# A minimal HTTP server that mimics Ollama /api/chat: it delays the reply
# and records the exact moment the client disconnects (upstream close).
# It also answers /api/version and /api/tags so is_available() works.

class FakeOllama:
    def __init__(self, delay: float = 30.0, reply: str = "fake reply"):
        self.delay = delay
        self.reply = reply
        self.disconnect_at: float | None = None
        self.requests = 0
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    def __enter__(self):
        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):
                pass

            def do_GET(self):
                if self.path == "/api/version":
                    body = json.dumps({"version": "9.9.9-test"}).encode()
                elif self.path == "/api/tags":
                    body = json.dumps({"models": [{"name": "qwen3:8b"}]}).encode()
                else:
                    body = b"{}"
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self):
                length = int(self.headers.get("Content-Length", 0))
                self.rfile.read(length)
                outer.requests += 1
                deadline = time.monotonic() + outer.delay
                self.connection.settimeout(0.05)
                # poll(), not select(): after thousands of tests the
                # socket fd can exceed select()'s FD_SETSIZE (1024),
                # which raised ValueError and killed the handler —
                # the model call then failed before Stop could act.
                poller = select.poll()
                poller.register(self.connection, select.POLLIN)
                while time.monotonic() < deadline:
                    if poller.poll(50):
                        try:
                            data = self.connection.recv(1, socket.MSG_PEEK)
                        except OSError:
                            data = b""
                        if data == b"":
                            outer.disconnect_at = time.monotonic()
                            return
                body = json.dumps(
                    {"message": {"role": "assistant", "content": outer.reply}}
                ).encode()
                try:
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                except OSError:
                    if outer.disconnect_at is None:
                        outer.disconnect_at = time.monotonic()

        class Server(ThreadingHTTPServer):
            daemon_threads = True
            # Default backlog (5) drops connections under suite load,
            # which made the model call fail before Stop could act.
            request_queue_size = 128
            allow_reuse_address = True

        self._server = Server(("127.0.0.1", 0), Handler)
        self._thread = threading.Thread(
            target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return self

    def __exit__(self, *exc):
        assert self._server is not None
        self._server.shutdown()
        self._server.server_close()

    @property
    def url(self) -> str:
        assert self._server is not None
        return f"http://127.0.0.1:{self._server.server_address[1]}"


# --- fake adapters ---------------------------------------------------------

class BlockingAdapter:
    """Blocks in achat until released. Holds the one-active-run slot."""

    def __init__(self):
        self.released = threading.Event()

    async def achat(self, messages, tools=None, model=None):
        await asyncio.to_thread(self.released.wait, 20)
        return {"role": "assistant", "content": "slow reply done"}

    def chat(self, messages, tools=None, model=None):
        self.released.wait(20)
        return {"role": "assistant", "content": "slow reply done"}


class SearchThenAnswerAdapter:
    """First asks the agent to search documents, then answers."""

    def __init__(self):
        self.calls = 0

    async def achat(self, messages, tools=None, model=None):
        self.calls += 1
        if self.calls == 1:
            return {"role": "assistant", "content": "", "tool_calls": [
                {"function": {"name": "search_documents",
                              "arguments": {"query": "Northline"}}},
            ]}
        return {"role": "assistant", "content": "Northline costs $48,000."}

    def chat(self, messages, tools=None, model=None):
        self.calls += 1
        if self.calls == 1:
            return {"role": "assistant", "content": "", "tool_calls": [
                {"function": {"name": "search_documents",
                              "arguments": {"query": "Northline"}}},
            ]}
        return {"role": "assistant", "content": "Northline costs $48,000."}


class DelayedAdapter:
    """Sync-only adapter: replies after a short sleep. Exercises the
    thread fallback path (no achat) in the race test."""

    def __init__(self, delay: float = 0.03):
        self.delay = delay

    def chat(self, messages, tools=None, model=None):
        time.sleep(self.delay)
        return {"role": "assistant", "content": "delayed reply"}


# --- helpers ---------------------------------------------------------------

def _client(tmp_path, adapter):
    """The real app, with a tmp database and the given model adapter."""
    from fastapi.testclient import TestClient
    from ora_dot.main import create_app

    app = create_app()
    app.state.db = Database(tmp_path / "test.sqlite3")
    app.state.settings = Settings(data_dir=tmp_path, workdir=tmp_path)
    app.state.skills = skills.load_skills()
    app.state.adapter = adapter
    return TestClient(app)


def _seed_proposals(db, settings):
    documents.create_document(db, settings, "Northline proposal", NORTHLINE)
    documents.create_document(db, settings, "Bluepeak proposal", BLUEPEAK)


def _start_chat(client, message=COMPARE_QUESTION, skill="document-compare"):
    r = client.post("/api/chat", json={"message": message, "skill": skill})
    assert r.status_code == 202, r.text
    run = r.json()
    assert run["run_id"].startswith("run-")
    return run


def _get_run(client, run_id):
    r = client.get(f"/api/chat/runs/{run_id}")
    assert r.status_code == 200, r.text
    return r.json()


def _wait_for(client, run_id, status, timeout=30.0):
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        last = _get_run(client, run_id)
        if last["status"] == status:
            return last
        time.sleep(0.05)
    raise AssertionError(
        f"run {run_id} never reached {status}; last state: {last}")


def _wait_for_stage(client, run_id, stage, timeout=30.0):
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        last = _get_run(client, run_id)
        if last["stage"] == stage:
            return last
        time.sleep(0.002)
    raise AssertionError(
        f"run {run_id} never reached stage {stage}; last state: {last}")


def _wait_for_terminal(client, run_id, timeout=30.0):
    """Wait until the run reaches any terminal state; return its record."""
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        last = _get_run(client, run_id)
        if last["status"] in ("done", "cancelled", "error"):
            return last
        time.sleep(0.02)
    raise AssertionError(
        f"run {run_id} never reached a terminal state; last state: {last}")


def _cancel_events(db):
    return [e for e in audit.list_events(db, limit=100)
            if e["kind"] == "chat" and e["action"] == "cancel"]


# --- acceptance tests ------------------------------------------------------

def test_stop_while_generating_closes_upstream(tmp_path):
    """Stop while generating: the in-flight Ollama request is closed,
    the worker frees, and the fake Ollama observes the disconnect.
    Reports the three latencies separately."""
    with FakeOllama(delay=30.0) as fake:
        settings = Settings(data_dir=tmp_path, workdir=tmp_path,
                            ollama_url=fake.url)
        db = Database(tmp_path / "test.sqlite3")
        _seed_proposals(db, settings)
        adapter = OllamaAdapter(settings)
        assert adapter.is_available(), "fake Ollama should look available"
        with _client(tmp_path, adapter) as client:
            client.app.state.db = db
            client.app.state.settings = settings
            started = _start_chat(client)
            run_id = started["run_id"]
            _wait_for_stage(client, run_id, "generating")
            t0 = time.monotonic()
            r = client.post(f"/api/chat/runs/{run_id}/stop")
            ack_roundtrip_ms = (time.monotonic() - t0) * 1000.0
            assert r.status_code == 200, r.text
            stop = r.json()
            assert stop["ok"] is True
            assert stop["stopped"] is True
            assert stop["reason"] == "requested"
            run = _wait_for(client, run_id, "cancelled")
            # (a) UI acknowledged Stop.
            assert ack_roundtrip_ms < 1000, f"ack round trip {ack_roundtrip_ms:.0f}ms"
            assert stop["ack_ms"] < 1000
            # (b) Dot's worker became free.
            assert run["worker_free_ms"] is not None
            assert run["worker_free_ms"] < 2000, run["worker_free_ms"]
            # (c) The upstream Ollama connection actually closed.
            assert run["upstream_closed_ms"] is not None
            assert run["upstream_closed_ms"] < 2000, run["upstream_closed_ms"]
            # Independent evidence: the fake Ollama saw the disconnect.
            assert fake.disconnect_at is not None
            assert fake.disconnect_at - t0 < 1.0
            assert run["result"] is None  # no reply, no late answer
            # History: user message + a clear cancellation marker, and
            # nothing else from the assistant.
            history = agent.get_history(db, run["conversation_id"])
            assert [m["role"] for m in history] == ["user", "assistant"]
            assert history[1]["content"] == agent.CANCELLED_MARKER
            # Audit: exactly one cancel event, and it says plainly that
            # completed actions were NOT undone.
            cancels = _cancel_events(db)
            assert len(cancels) == 1
            assert cancels[0]["status"] == "cancelled"
            assert "not undone" in cancels[0]["detail"]
            # No late reply arrives afterwards.
            time.sleep(0.5)
            assert _get_run(client, run_id)["result"] is None
        # The shared Ollama service is untouched: still up, still
        # listing the model. (Nothing was stopped or unloaded.)
        assert adapter.is_available()
        assert any(m["name"] == "qwen3:8b" for m in adapter.list_models())


def test_stop_while_queued(tmp_path):
    """Stop while queued: the second run never starts, the first run is
    unaffected, and the slot frees for the next run."""
    adapter = BlockingAdapter()
    db = Database(tmp_path / "test.sqlite3")
    settings = Settings(data_dir=tmp_path, workdir=tmp_path)
    with _client(tmp_path, adapter) as client:
        client.app.state.db = db
        client.app.state.settings = settings
        first = _start_chat(client, message="first slow question",
                            skill="general-assistant")
        _wait_for_stage(client, first["run_id"], "generating")
        second = _start_chat(client, message="second question",
                             skill="general-assistant")
        queued = _get_run(client, second["run_id"])
        assert queued["stage"] == "queued"
        assert queued["status"] == "running"
        r = client.post(f"/api/chat/runs/{second['run_id']}/stop")
        assert r.status_code == 200
        assert r.json()["stopped"] is True
        assert r.json()["reason"] == "requested"
        run = _wait_for(client, second["run_id"], "cancelled")
        assert run["result"] is None
        # The queued run never created a conversation: no user message
        # was saved for a run that never started.
        assert run["conversation_id"] is None
        # The first run is untouched and still generating.
        still = _get_run(client, first["run_id"])
        assert still["status"] == "running"
        assert still["stage"] == "generating"
        adapter.released.set()
        done = _wait_for(client, first["run_id"], "done")
        assert done["result"]["reply"] == "slow reply done"
        # The slot is free: a new run starts and finishes at once.
        third = _start_chat(client, message="third question",
                            skill="general-assistant")
        done3 = _wait_for(client, third["run_id"], "done")
        assert done3["result"]["reply"] == "slow reply done"


def test_stop_while_reading(tmp_path):
    """Stop while reading documents: the completed search stays in the
    audit log as completed, the run is cancelled, and no reply is saved."""
    db = Database(tmp_path / "test.sqlite3")
    settings = Settings(data_dir=tmp_path, workdir=tmp_path)
    _seed_proposals(db, settings)
    # Slow the content scan down so the "reading" stage is observable:
    # 400 documents of ~80 KB each.
    filler = "filler text about budgets and schedules. " * 2000
    for i in range(400):
        documents.create_document(db, settings, f"Filler {i}", filler)
    adapter = SearchThenAnswerAdapter()
    with _client(tmp_path, adapter) as client:
        client.app.state.db = db
        client.app.state.settings = settings
        started = _start_chat(client)
        run_id = started["run_id"]
        _wait_for_stage(client, run_id, "reading")
        r = client.post(f"/api/chat/runs/{run_id}/stop")
        assert r.status_code == 200
        assert r.json()["stopped"] is True
        run = _wait_for(client, run_id, "cancelled")
        assert run["result"] is None
        assert "reading" in run["stage_at"]
        # The search that was running when the stop landed finishes in
        # its thread afterwards: its audit row lands late, and it stands
        # as a completed action — the cancel does not call it an undo.
        # (The run itself was already cancelled; only the audit shows
        # the tool finishing.)
        deadline = time.monotonic() + 5.0
        tool_events = []
        while time.monotonic() < deadline:
            tool_events = [e for e in audit.list_events(db, limit=100)
                           if e["kind"] == "tool"
                           and e["action"] == "search_documents"]
            if tool_events:
                break
            time.sleep(0.05)
        assert tool_events, "the search should have run and been logged"
        assert all(e["status"] == "ok" for e in tool_events)
        cancels = _cancel_events(db)
        assert len(cancels) == 1
        assert "not undone" in cancels[0]["detail"]
        history = agent.get_history(db, run["conversation_id"])
        assert [m["role"] for m in history] == ["user", "assistant"]
        assert history[1]["content"] == agent.CANCELLED_MARKER


def test_stop_race_with_completion(tmp_path):
    """Stop racing completion: whichever wins, the history matches the
    run state — a done run keeps its reply, a cancelled run keeps only
    the marker. Neither is ever both."""
    db = Database(tmp_path / "test.sqlite3")
    settings = Settings(data_dir=tmp_path, workdir=tmp_path)
    adapter = DelayedAdapter(delay=0.03)
    outcomes = {"done": 0, "cancelled": 0}
    with _client(tmp_path, adapter) as client:
        client.app.state.db = db
        client.app.state.settings = settings
        for i in range(20):
            started = _start_chat(client, message=f"race question {i}",
                                  skill="general-assistant")
            run_id = started["run_id"]
            time.sleep([0.005, 0.015, 0.025, 0.035, 0.045][i % 5])
            r = client.post(f"/api/chat/runs/{run_id}/stop")
            assert r.status_code == 200
            reason = r.json()["reason"]
            # The stop may land just before or just after completion:
            # wait for whichever terminal state the run actually reaches.
            final = _wait_for_terminal(client, run_id, timeout=5.0)
            # A stop after completion must not retroactively cancel it.
            if final["status"] == "done":
                outcomes["done"] += 1
                assert reason in ("requested", "already_completed")
                if reason == "already_completed":
                    assert r.json()["stopped"] is False
                assert final["result"]["reply"] == "delayed reply"
                history = agent.get_history(db, final["conversation_id"])
                assert history[-1]["content"] == "delayed reply"
            else:
                outcomes["cancelled"] += 1
                assert reason == "requested"
                assert final["result"] is None
                history = agent.get_history(db, final["conversation_id"])
                assert history[-1]["content"] == agent.CANCELLED_MARKER
    # Both sides of the race were actually exercised.
    assert outcomes["done"] >= 1, outcomes
    assert outcomes["cancelled"] >= 1, outcomes


def test_double_click_stop_is_safe(tmp_path):
    """Two Stops in a row: the second is a no-op, never an error, and
    the run is cancelled exactly once in the audit log."""
    with FakeOllama(delay=30.0) as fake:
        settings = Settings(data_dir=tmp_path, workdir=tmp_path,
                            ollama_url=fake.url)
        db = Database(tmp_path / "test.sqlite3")
        adapter = OllamaAdapter(settings)
        with _client(tmp_path, adapter) as client:
            client.app.state.db = db
            client.app.state.settings = settings
            started = _start_chat(client)
            run_id = started["run_id"]
            _wait_for_stage(client, run_id, "generating")
            first = client.post(f"/api/chat/runs/{run_id}/stop")
            assert first.status_code == 200
            assert first.json()["reason"] == "requested"
            second = client.post(f"/api/chat/runs/{run_id}/stop")
            assert second.status_code == 200
            assert second.json()["ok"] is True
            assert second.json()["reason"] in (
                "already_requested", "already_cancelled")
            run = _wait_for(client, run_id, "cancelled")
            assert run["result"] is None
            assert run["stop_calls"] == 2
            assert len(_cancel_events(db)) == 1


def test_new_run_after_stop_works(tmp_path):
    """Immediately after a Stop, a new chat runs: no stuck busy state,
    no late reply from the cancelled run, no restart needed."""
    with FakeOllama(delay=30.0) as fake:
        settings = Settings(data_dir=tmp_path, workdir=tmp_path,
                            ollama_url=fake.url)
        db = Database(tmp_path / "test.sqlite3")
        _seed_proposals(db, settings)
        adapter = OllamaAdapter(settings)
        with _client(tmp_path, adapter) as client:
            client.app.state.db = db
            client.app.state.settings = settings
            started = _start_chat(client)
            run_id = started["run_id"]
            _wait_for_stage(client, run_id, "generating")
            r = client.post(f"/api/chat/runs/{run_id}/stop")
            assert r.json()["stopped"] is True
            _wait_for(client, run_id, "cancelled")
            # The upstream is free now: the fake answers at once.
            fake.delay = 0.0
            nxt = _start_chat(client, message="a fresh question",
                              skill="general-assistant")
            done = _wait_for(client, nxt["run_id"], "done")
            assert done["result"]["reply"] == "fake reply"
            history = agent.get_history(db, done["conversation_id"])
            assert history[-1]["content"] == "fake reply"
            # And the cancelled run never gains a late reply.
            assert _get_run(client, run_id)["status"] == "cancelled"
            assert _get_run(client, run_id)["result"] is None


def test_stop_completed_run_not_cancelled(tmp_path):
    """Stop after completion: already_completed, the reply stands."""
    db = Database(tmp_path / "test.sqlite3")
    settings = Settings(data_dir=tmp_path, workdir=tmp_path)
    adapter = SearchThenAnswerAdapter()
    with _client(tmp_path, adapter) as client:
        client.app.state.db = db
        client.app.state.settings = settings
        started = _start_chat(client, message="hi", skill="general-assistant")
        run_id = started["run_id"]
        done = _wait_for(client, run_id, "done")
        r = client.post(f"/api/chat/runs/{run_id}/stop")
        assert r.status_code == 200
        assert r.json()["stopped"] is False
        assert r.json()["reason"] == "already_completed"
        assert _get_run(client, run_id)["status"] == "done"
        assert _get_run(client, run_id)["result"]["reply"] == "Northline costs $48,000."
        assert done["result"]["reply"] == "Northline costs $48,000."


def test_stop_unknown_run_404(tmp_path):
    db = Database(tmp_path / "test.sqlite3")
    settings = Settings(data_dir=tmp_path, workdir=tmp_path)
    with _client(tmp_path, SearchThenAnswerAdapter()) as client:
        client.app.state.db = db
        client.app.state.settings = settings
        r = client.post("/api/chat/runs/run-doesnotexist/stop")
        assert r.status_code == 404
        r = client.get("/api/chat/runs/run-doesnotexist")
        assert r.status_code == 404


def test_run_stages_are_real_not_percentages(tmp_path):
    """Stages observed live — queued, generating, done — with human
    labels and no fake progress percentage anywhere in the payload."""
    db = Database(tmp_path / "test.sqlite3")
    settings = Settings(data_dir=tmp_path, workdir=tmp_path)
    adapter = BlockingAdapter()
    with _client(tmp_path, adapter) as client:
        client.app.state.db = db
        client.app.state.settings = settings
        started = _start_chat(client, message="stages question",
                              skill="general-assistant")
        run_id = started["run_id"]
        seen = {started["stage"]}
        _wait_for_stage(client, run_id, "generating")
        seen.add("generating")
        run = _get_run(client, run_id)
        assert run["stage_label"] == "Generating"
        assert "%" not in json.dumps(run)
        adapter.released.set()
        done = _wait_for(client, run_id, "done")
        seen.add("done")
        assert seen == {"queued", "generating", "done"}
        assert done["stage_label"] == "Done"
        assert done["stage_at"]["queued"] <= done["stage_at"]["generating"]
        assert done["stage_at"]["generating"] <= done["stage_at"]["done"]
