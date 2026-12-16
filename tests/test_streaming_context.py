"""Lane A (Dot v2 streaming + context) acceptance tests.

Covers: token-budgeted history (3.6) that never hard-fails (3.5),
background session summaries (3.2), the context meter's numbers
(3.7), the SSE token stream + TTFT (1.1/10.1), Stop keeping the
partial reply (1.15), the GPU/VRAM indicator (10.9), and the
quant / GPU-layer picker (10.11).

Every test runs against the real HTTP API (TestClient) and the real
agent loop unless it says otherwise. The model is a fake adapter or
a fake Ollama HTTP server — never a real Ollama.
"""

import asyncio
import json
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import agent, context, skills
from ora_dot.config import Settings
from ora_dot.database import Database
from ora_dot.models import OllamaAdapter
from ora_dot.runs import CANCELLED_MARKER

# --- helpers ---------------------------------------------------------------

def _client(tmp_path, adapter, num_ctx=None):
    """The real app, with a tmp database and the given model adapter.

    The TestClient is entered (one persistent portal) on purpose:
    starlette's bare TestClient opens a fresh portal — a fresh event
    loop — per request and cancels the background worker task when
    the request ends, so a chat run that awaits anything real (a
    streamed chunk) would be killed before it finishes. Entering
    the client keeps one loop alive, so runs survive across polls,
    exactly like the real server. The portal thread is a daemon and
    dies with the test process; the lifespan exit is never run, which
    is fine here (the scheduler is forced off by conftest).
    """
    from fastapi.testclient import TestClient
    from ora_dot.main import create_app

    app = create_app()
    app.state.db = Database(tmp_path / "test.sqlite3")
    settings = Settings(data_dir=tmp_path, workdir=tmp_path)
    if num_ctx is not None:
        settings.num_ctx = num_ctx
        # An explicitly passed window beats the per-model size tiers
        # (Part E G28) — that is what this knob is for in tests.
        settings.num_ctx_explicit = True
    app.state.settings = settings
    app.state.skills = skills.load_skills()
    app.state.adapter = adapter
    client = TestClient(app)
    client.__enter__()
    return client


def _wait_for(client, run_id, status, timeout=10.0):
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        last = client.get(f"/api/chat/runs/{run_id}").json()
        if last["status"] == status:
            return last
        time.sleep(0.05)
    raise AssertionError(
        f"run {run_id} never reached {status}; last state: {last}")


class StreamAdapter:
    """Yields the reply in chunks, then finishes. Records the
    messages it was sent, so tests can assert the budgeted prompt."""

    def __init__(self, chunks=("Hel", "Hello.", "Hello world."), delay=0.01):
        self.chunks = list(chunks)
        self.delay = delay
        self.seen_messages: list[list[dict]] | None = None

    def is_available(self) -> bool:
        return True

    def list_models(self) -> list[dict]:
        return [{"name": "qwen3:8b"}]

    def ps(self) -> list[dict]:
        return []

    async def achat_stream(self, messages, tools=None, model=None):
        self.seen_messages = messages
        text = ""
        for c in self.chunks:
            await asyncio.sleep(self.delay)
            text = c
            yield {"role": "assistant", "content": text,
                   "tool_calls": [], "done": c == self.chunks[-1]}

    async def achat(self, messages, tools=None, model=None):
        return {"role": "assistant", "content": "summary: things happened"}


class BlockingStreamAdapter:
    """Streams a partial reply, then blocks until released — the
    Stop-keeps-partial test stops it mid-stream."""

    def __init__(self):
        self.released = threading.Event()

    def is_available(self) -> bool:
        return True

    def list_models(self) -> list[dict]:
        return [{"name": "qwen3:8b"}]

    def ps(self) -> list[dict]:
        return []

    async def achat_stream(self, messages, tools=None, model=None):
        yield {"role": "assistant", "content": "Partial answer here. ",
               "tool_calls": [], "done": False}
        await asyncio.to_thread(self.released.wait, 20)
        yield {"role": "assistant", "content": "Partial answer here. done.",
               "tool_calls": [], "done": True}

    async def achat(self, messages, tools=None, model=None):
        return {"role": "assistant", "content": "summary"}


class FakeOllama:
    """Minimal Ollama HTTP server: NDJSON streaming /api/chat with a
    delay between chunks, plus /api/version, /api/tags, /api/ps."""

    def __init__(self, chunks=("tok1 ", "tok2 ", "tok3."), chunk_delay=0.05,
                 ps_models=None, extra_models=None, show_caps=None,
                 strict_models=False, tags=None):
        self.chunks = list(chunks)
        self.chunk_delay = chunk_delay
        self.ps_models = ps_models if ps_models is not None else []
        # The /api/tags list. Default is the two-model set every
        # older test sees; `tags` replaces it wholesale (a test can
        # simulate a PC with no qwen3:8b), `extra_models` appends.
        base_tags = [
            {"name": "qwen3:8b", "size": 5000000000},
            {"name": "qwen3:4b", "size": 2500000000},
        ]
        self.tags = list(tags) if tags is not None else base_tags
        self.tags += list(extra_models or [])
        # Capabilities per model for /api/show. Defaults give the two
        # base models ["completion"]; a name absent from this map AND
        # from /api/tags gets a 404, like real Ollama.
        self.show_caps = dict(show_caps or {})
        # When True, /api/chat 404s for a model that is not in
        # /api/tags — real Ollama's behaviour for a missing model.
        # Default False keeps the old lenient behaviour for the
        # streaming tests, which never check the model name.
        self.strict_models = strict_models
        self.requests: list[dict] = []
        # G23 proof: the handler records whether the client closed
        # the stream early (Stop) and how many chunks it got out.
        self.disconnected = False
        self.chunks_written = 0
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
                    body = json.dumps({"version": "0.12.0"}).encode()
                elif self.path == "/api/tags":
                    body = json.dumps(
                        {"models": list(outer.tags)}).encode()
                elif self.path == "/api/ps":
                    body = json.dumps({"models": outer.ps_models}).encode()
                else:
                    body = b"{}"
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self):
                length = int(self.headers.get("Content-Length", 0))
                payload = json.loads(self.rfile.read(length) or b"{}")
                outer.requests.append(payload)
                if self.path == "/api/show":
                    # Ollama's model detail: capabilities, or 404 for
                    # a model that is not installed.
                    name = payload.get("name", "")
                    known = {m["name"] for m in outer.tags} \
                        | set(outer.show_caps)
                    if name not in known:
                        body = json.dumps(
                            {"error": f"model '{name}' not found"}).encode()
                        self.send_response(404)
                    else:
                        caps = outer.show_caps.get(name, ["completion"])
                        body = json.dumps(
                            {"model": name,
                             "capabilities": caps}).encode()
                        self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                if (outer.strict_models and self.path == "/api/chat"
                        and payload.get("model") not in
                        {m["name"] for m in outer.tags}):
                    body = json.dumps({"error": "model "
                                       f"'{payload.get('model')}' not found, "
                                       "try pulling it first"}).encode()
                    self.send_response(404)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                stream = bool(payload.get("stream"))
                if not stream:
                    body = json.dumps({"message": {
                        "role": "assistant",
                        "content": "".join(outer.chunks)}}).encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                self.send_response(200)
                self.send_header("Content-Type",
                                 "application/x-ndjson")
                self.end_headers()
                acc = ""
                for i, c in enumerate(outer.chunks):
                    time.sleep(outer.chunk_delay)
                    acc += c
                    last = i == len(outer.chunks) - 1
                    line = json.dumps({
                        "model": "qwen3:8b",
                        "created_at": "2026-11-26T00:00:00Z",
                        "message": {"role": "assistant", "content": c},
                        "done": last,
                        "total_duration": 1000,
                    }) + "\n"
                    try:
                        self.wfile.write(line.encode())
                        self.wfile.flush()
                        outer.chunks_written += 1
                    except OSError:
                        # The client went away mid-stream (Stop closed
                        # the HTTP connection) — that is the abort.
                        outer.disconnected = True
                        return

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._server.daemon_threads = True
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


# --- 3.6/3.5: token budget, never hard-fails -------------------------------

def test_context_estimate_and_budget():
    assert context.estimate_tokens("") == 0
    assert context.estimate_tokens("hello world") == 2  # 11 chars / 4
    history = [{"role": "user", "content": "x" * 400},   # ~100 tokens
               {"role": "assistant", "content": "y" * 400},
               {"role": "user", "content": "z" * 400}]
    kept, dropped = context.select_history(history, 150)
    # Newest first: the last message + one more fit (200 > 150 stops).
    assert len(kept) == 1
    assert kept[0]["content"] == "z" * 400
    assert dropped == 2
    # The 30-message cap applies on top of the token budget.
    long_history = [{"role": "user", "content": "hi"}] * 40
    kept, dropped = context.select_history(long_history, 10 ** 9)
    assert len(kept) == 30
    assert dropped == 10
    # A zero budget keeps nothing but never raises.
    kept, dropped = context.select_history(history, 0)
    assert kept == [] and dropped == 3


def test_context_build_never_hard_fails():
    # A huge history against a tiny window: the prompt keeps the
    # system prompt + the newest turn, reports the truncation, and
    # never raises — there is no "CHAT MEMORY FULL" path.
    history = [{"role": "user", "content": "word " * 500}] * 20
    messages, usage, dropped = context.build_prompt_messages(
        "system", history, "", 1024, 256)
    assert messages[0]["role"] == "system"
    assert usage["truncated"] is True
    assert usage["dropped_messages"] == 19
    assert len(dropped) == 19
    assert usage["used_tokens_est"] <= 1024
    # Empty history is fine too.
    messages, usage, dropped = context.build_prompt_messages(
        "system", [], "", 8192, 1024)
    assert messages == [{"role": "system", "content": "system"}]
    assert usage["dropped_messages"] == 0
    # A stored summary goes in as a second system message.
    messages, usage, _ = context.build_prompt_messages(
        "system", history[:1], "we talked about Biscuit", 8192, 1024)
    assert usage["summary_used"] is True
    assert any("Biscuit" in m["content"] for m in messages)


def test_context_usage_report_is_honest():
    history = [{"role": "user", "content": "hello"}]
    usage = context.context_usage("sys", history, "", 8192, 1024)
    assert usage["limit_tokens"] == 8192
    assert usage["reserve_tokens"] == 1024
    assert usage["used_tokens_est"] > 0
    assert 0 <= usage["percent"] <= 100


# --- 3.2: session summaries ------------------------------------------------

def test_summarise_failure_never_breaks_the_turn():
    class FailingAdapter:
        async def achat(self, messages, tools=None, model=None):
            raise RuntimeError("model down")

    async def _run():
        assert await context.summarise_dropped(
            FailingAdapter(), [{"role": "user", "content": "hi"}]) is None

    asyncio.run(_run())


def test_summary_roundtrip(tmp_path):
    db = Database(tmp_path / "s.sqlite3")
    cid = agent.ensure_conversation(db, None, "test chat")
    assert context.get_summary(db, cid) == ""
    context.save_summary(db, cid, "we talked about Biscuit")
    assert context.get_summary(db, cid) == "we talked about Biscuit"

    async def _run():
        await context.refresh_summary_if_needed(
            db, Settings(data_dir=tmp_path), StreamAdapter(), cid,
            [{"role": "user", "content": "tell me about Biscuit"}])

    asyncio.run(_run())
    assert "summary" in context.get_summary(db, cid).lower()

    async def _noop():
        # Nothing dropped -> no model call, no change.
        await context.refresh_summary_if_needed(
            db, Settings(data_dir=tmp_path), StreamAdapter(), cid, [])

    asyncio.run(_noop())
    assert "summary" in context.get_summary(db, cid).lower()


def test_migration_v12_adds_summary_column(tmp_path):
    db = Database(tmp_path / "m.sqlite3")
    cols = {r[1] for r in db.query("PRAGMA table_info(conversations)")}
    assert "summary" in cols
    versions = {r[0] for r in db.query("SELECT version FROM schema_migrations")}
    assert 12 in versions
    # Opening again is idempotent — no duplicate-migration error.
    Database(tmp_path / "m.sqlite3")
    cols = {r[1] for r in db.query("PRAGMA table_info(conversations)")}
    assert "summary" in cols


# --- 1.1/10.1: streaming + TTFT -------------------------------------------

def test_achat_stream_yields_chunks_with_first_chunk_prompt():
    with FakeOllama(chunks=("tok1 ", "tok2 ", "tok3.")) as fake:
        adapter = OllamaAdapter(Settings(
            data_dir=Path("/tmp"), ollama_url=fake.url))

        async def collect():
            chunks = []
            async for chunk in adapter.achat_stream(
                    [{"role": "user", "content": "hi"}]):
                chunks.append(chunk)
            return chunks

        chunks = asyncio.run(collect())
    assert chunks[0]["content"] == "tok1 "
    assert chunks[0]["done"] is False
    assert chunks[-1]["content"] == "tok1 tok2 tok3."
    assert chunks[-1]["done"] is True
    # The streamed request carries the temp lock + num_ctx in options.
    assert fake.requests[0]["stream"] is True
    assert fake.requests[0]["options"]["temperature"] == 0
    assert fake.requests[0]["options"]["num_ctx"] == 16384
    assert "num_ctx" not in fake.requests[0]


def test_stream_payload_num_gpu(tmp_path, monkeypatch):
    import httpx

    seen = {}

    class FakeResp:
        status_code = 200

        def json(self):
            return {"message": {"role": "assistant", "content": "hi"}}

    def fake_post(url, json=None, timeout=None, trust_env=None):
        seen["payload"] = json
        return FakeResp()

    monkeypatch.setattr(httpx, "post", fake_post)
    # Auto (-1): num_gpu is omitted — Ollama decides.
    adapter = OllamaAdapter(Settings(data_dir=tmp_path))
    adapter.chat([{"role": "user", "content": "hi"}])
    assert "num_gpu" not in seen["payload"]["options"]
    assert seen["payload"]["options"]["num_ctx"] == 16384
    # All-GPU (999): num_gpu is sent.
    adapter = OllamaAdapter(Settings(data_dir=tmp_path, num_gpu=999))
    adapter.chat([{"role": "user", "content": "hi"}])
    assert seen["payload"]["options"]["num_gpu"] == 999


def test_agent_turn_reports_ttft_and_context(tmp_path):
    adapter = StreamAdapter()
    client = _client(tmp_path, adapter)
    r = client.post("/api/chat", json={"message": "hello"})
    assert r.status_code == 202, r.text
    run = _wait_for(client, r.json()["run_id"], "done")
    result = run["result"]
    assert result["status"] == "ok"
    assert result["reply"] == "Hello world."
    # TTFT is a real measured number, and the full time is >= it.
    assert isinstance(result["ttft_ms"], (int, float))
    assert result["ttft_ms"] >= 0
    assert result["total_ms"] >= result["ttft_ms"]
    assert result["streamed"] is True
    assert run["ttft_ms"] == result["ttft_ms"]
    # The context usage of the turn's prompt is reported.
    usage = result["context"]
    assert usage["limit_tokens"] == 16384
    assert usage["used_tokens_est"] > 0
    assert usage["history_messages"] >= 1
    assert usage["dropped_messages"] == 0
    assert usage["truncated"] is False


def test_sse_stream_delivers_tokens_before_done(tmp_path):
    adapter = StreamAdapter(chunks=("Hel", "Hello.", "Hello world."),
                            delay=0.05)
    client = _client(tmp_path, adapter)
    r = client.post("/api/chat", json={"message": "hello"})
    run_id = r.json()["run_id"]
    tokens: list[str] = []
    done_run = None
    deadline = time.monotonic() + 10
    with client.stream("GET", f"/api/chat/runs/{run_id}/stream") as resp:
        assert resp.status_code == 200, resp.text
        for line in resp.iter_lines():
            if time.monotonic() > deadline:
                raise AssertionError("SSE stream never finished")
            if not line.startswith("data:"):
                continue
            event = json.loads(line[5:].strip())
            if event["type"] == "token":
                # A reset event carries the FULL current text (a
                # chunk can revise the tail — "Hello." becomes
                # "Hello world.", which does not start with "Hello.")
                # — so it replaces the live text, exactly like the
                # UI does; a plain token appends.
                if event.get("reset"):
                    tokens = [event["text"]]
                else:
                    tokens.append(event["text"])
            elif event["type"] == "done":
                done_run = event["run"]
                break
    assert tokens, "no token events arrived before done"
    assert "".join(tokens) == "Hello world."
    assert done_run is not None
    assert done_run["status"] == "done"
    assert done_run["result"]["reply"] == "Hello world."


def test_sse_unknown_run_is_404(tmp_path):
    client = _client(tmp_path, StreamAdapter())
    r = client.get("/api/chat/runs/run-nope/stream")
    assert r.status_code == 404


# --- 1.15: Stop keeps the partial reply ------------------------------------

def test_stop_keeps_partial_reply(tmp_path):
    adapter = BlockingStreamAdapter()
    client = _client(tmp_path, adapter)
    r = client.post("/api/chat", json={"message": "tell me a long story"})
    run_id = r.json()["run_id"]
    # Wait until the partial text has streamed in.
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        state = client.get(f"/api/chat/runs/{run_id}").json()
        if state.get("partial_reply"):
            break
        time.sleep(0.05)
    assert state["partial_reply"] == "Partial answer here. "
    assert state["ttft_ms"] is not None
    r = client.post(f"/api/chat/runs/{run_id}/stop")
    assert r.status_code == 200
    run = _wait_for(client, run_id, "cancelled")
    assert run["status"] == "cancelled"
    # The history keeps the partial text, marked as stopped — never
    # presented as a finished answer, never dropped. cancel_note
    # strips the partial first, so the trailing space is gone.
    history = client.get(
        f"/api/conversations/{run['conversation_id']}").json()
    assert history["messages"][-1]["content"] == (
        "Partial answer here.\n\n" + CANCELLED_MARKER)
    adapter.released.set()


def test_stop_without_partial_keeps_marker_only(tmp_path):
    # A non-streaming adapter that blocks: no partial text exists, so
    # the saved note is exactly the marker (the old stop tests'
    # contract, unchanged).
    class BlockingAdapter:
        async def achat(self, messages, tools=None, model=None):
            await asyncio.sleep(30)
            return {"role": "assistant", "content": "too late"}

    client = _client(tmp_path, BlockingAdapter())
    r = client.post("/api/chat", json={"message": "hello"})
    run_id = r.json()["run_id"]
    time.sleep(0.3)
    client.post(f"/api/chat/runs/{run_id}/stop")
    run = _wait_for(client, run_id, "cancelled")
    history = client.get(
        f"/api/conversations/{run['conversation_id']}").json()
    assert history["messages"][-1]["content"] == CANCELLED_MARKER


# --- 3.7/3.2: conversation endpoint -----------------------------------------

def test_conversation_endpoint_reports_summary_and_context(tmp_path):
    client = _client(tmp_path, StreamAdapter(), num_ctx=1024)
    db = client.app.state.db
    cid = agent.ensure_conversation(db, None, "long chat")
    for i in range(30):
        agent.save_message(db, cid, "user", f"question {i} " + "word " * 200)
        agent.save_message(db, cid, "assistant", f"answer {i} " + "word " * 200)
    context.save_summary(db, cid, "we talked about Biscuit")
    r = client.get(f"/api/conversations/{cid}")
    assert r.status_code == 200
    d = r.json()
    assert d["summary"] == "we talked about Biscuit"
    assert d["message_count"] == 60
    assert d["context"]["limit_tokens"] == 1024
    assert d["context"]["truncated"] is True
    assert d["context"]["dropped_messages"] > 0
    assert d["context"]["summary_used"] is True
    # The list endpoint carries the summary too.
    listed = client.get("/api/conversations").json()["conversations"]
    row = next(c for c in listed if c["id"] == cid)
    assert row["summary"] == "we talked about Biscuit"
    assert row["message_count"] == 60


# --- 10.9: GPU indicator ----------------------------------------------------

def test_gpu_status_ollama_down(tmp_path):
    settings = Settings(data_dir=tmp_path, workdir=tmp_path,
                        ollama_url="http://127.0.0.1:1")
    client = _client(tmp_path, StreamAdapter())
    client.app.state.settings = settings
    client.app.state.adapter = OllamaAdapter(settings)
    r = client.get("/api/gpu-status")
    assert r.status_code == 200
    d = r.json()
    assert d["ollama_available"] is False
    assert d["busy"] is False
    assert d["vram_bytes"] == 0
    assert d["models_loaded"] == []


def test_gpu_status_with_fake_ps(tmp_path):
    ps_models = [
        {"name": "qwen3:8b", "size": 5000000000,
         "size_vram": 5000000000, "context": 8192},
    ]
    with FakeOllama(ps_models=ps_models) as fake:
        settings = Settings(data_dir=tmp_path, workdir=tmp_path,
                            ollama_url=fake.url)
        client = _client(tmp_path, StreamAdapter())
        client.app.state.settings = settings
        client.app.state.adapter = OllamaAdapter(settings)
        r = client.get("/api/gpu-status")
        assert r.status_code == 200
        d = r.json()
        assert d["ollama_available"] is True
        assert d["busy"] is False
        assert d["vram_bytes"] == 5000000000
        assert d["models_loaded"][0]["name"] == "qwen3:8b"
        assert d["models_loaded"][0]["context"] == 8192
        # Busy is true while a run is generating.
        slow = StreamAdapter(chunks=("a", "b"), delay=2.0)
        client.app.state.adapter = slow
        started = client.post("/api/chat", json={"message": "hi"})
        run_id = started.json()["run_id"]
        time.sleep(0.3)
        busy = client.get("/api/gpu-status").json()
        assert busy["busy"] is True
        client.post(f"/api/chat/runs/{run_id}/stop")
        _wait_for(client, run_id, "cancelled")
        assert client.get("/api/gpu-status").json()["busy"] is False


# --- 10.11: quant / GPU-layer picker ----------------------------------------

def test_model_select_accepts_installed_refuses_unknown(tmp_path):
    with FakeOllama() as fake:
        settings = Settings(data_dir=tmp_path, workdir=tmp_path,
                            ollama_url=fake.url)
        client = _client(tmp_path, StreamAdapter())
        client.app.state.settings = settings
        client.app.state.adapter = OllamaAdapter(settings)
        # Installed: switch works and sticks.
        r = client.post("/api/models/select", json={"model": "qwen3:4b"})
        assert r.status_code == 200, r.text
        assert r.json()["model"] == "qwen3:4b"
        assert settings.model == "qwen3:4b"
        # No owner set up -> not persisted, and the reply says so.
        assert r.json()["persisted"] is False
        # Unknown: refused, never silently swapped.
        r = client.post("/api/models/select", json={"model": "llama3:70b"})
        assert r.status_code == 400
        assert settings.model == "qwen3:4b"
        # Ambiguous family name with two quants installed: refused.
        r = client.post("/api/models/select", json={"model": "qwen3"})
        assert r.status_code == 400
        assert settings.model == "qwen3:4b"


def test_health_reports_num_ctx(tmp_path):
    client = _client(tmp_path, StreamAdapter())
    d = client.get("/api/health").json()
    assert d["num_ctx"] == 16384
    assert d["num_gpu"] == -1
    assert d["model"] == "qwen3:8b"


# --- config -----------------------------------------------------------------

def test_config_num_ctx_env(monkeypatch):
    monkeypatch.setenv("ORA_DOT_NUM_CTX", "4096")
    assert Settings.from_env().num_ctx == 4096
    monkeypatch.setenv("ORA_DOT_NUM_CTX", "not-a-number")
    assert Settings.from_env().num_ctx == 16384
    monkeypatch.setenv("ORA_DOT_NUM_CTX", "512")
    assert Settings.from_env().num_ctx == 1024  # clamped, never below
    monkeypatch.setenv("ORA_DOT_NUM_GPU", "999")
    assert Settings.from_env().num_gpu == 999
    monkeypatch.setenv("ORA_DOT_CONTEXT_RESERVE_TOKENS", "2048")
    assert Settings.from_env().context_reserve_tokens == 2048


def test_regression_sse_final_tokens_not_lost_when_run_ends_mid_loop(tmp_path):
    """Root cause: stream_run read partial_reply and THEN status. A run
    that finished between the two reads sent `done` without the last
    slice (CI flake: 'Hello.' != 'Hello world.'). Made deterministic:
    the run completes inside the partial_reply read itself."""
    from ora_dot.runs import Run

    class _FinishesDuringRead(Run):
        _reads = 0

        @property
        def partial_reply(self):  # type: ignore[override]
            self._reads += 1
            text = self.__dict__.get("_partial", "")
            if self._reads == 1:
                # first read sees the early text; the run then ends and
                # its final text lands before status is looked at
                self.__dict__["_partial"] = "Hello world."
                self.status = "done"
            return text

        @partial_reply.setter
        def partial_reply(self, v):
            self.__dict__["_partial"] = v

    client = _client(tmp_path, StreamAdapter())
    run = _FinishesDuringRead("hi", None, None, "owner")
    run.__dict__["_partial"] = "Hello."
    client.app.state.runs._runs[run.id] = run
    tokens: list[str] = []
    with client.stream("GET", f"/api/chat/runs/{run.id}/stream") as resp:
        for line in resp.iter_lines():
            if not line.startswith("data:"):
                continue
            ev = json.loads(line[5:].strip())
            if ev["type"] == "token":
                tokens.append(ev["text"]) if not ev.get("reset") else tokens.__setitem__(slice(None), [ev["text"]])
            elif ev["type"] == "done":
                break
    assert "".join(tokens) == "Hello world."
