"""Part E Week 1 (Dot v2 presentation, v3-corrected master) tests.

Covers: G23 Stop really aborts the generate (task cancel + per-chunk
flag check + generator close, proven at the adapter level and at the
HTTP level against a fake Ollama), G25 the real Qwen tokenizer
before send, G28 num_ctx per model, G26 the context-overflow guard,
plus the Week 1 presentation specs from the Part F extension:
spec 18 tool-call trace, spec 20 Ollama-down card, spec 8 Retry.

Every test runs against the real HTTP API (TestClient) and the real
agent loop unless it says otherwise. The model is a fake adapter or
a fake Ollama HTTP server — never a real Ollama.
"""

import asyncio
import json
import sys
import threading
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from ora_dot import agent, context, skills, tokenizer, trace  # noqa: E402
from ora_dot.config import Settings  # noqa: E402
from ora_dot.database import Database  # noqa: E402
from ora_dot.models import OllamaAdapter, OllamaError  # noqa: E402
from ora_dot.runs import CANCELLED_MARKER  # noqa: E402

try:  # tests/ is a package (has __init__.py) under pytest
    from tests.test_streaming_context import (  # noqa: E402
        FakeOllama, _client, _wait_for, StreamAdapter,
    )
except ImportError:  # direct file run
    from test_streaming_context import (  # noqa: E402
        FakeOllama, _client, _wait_for, StreamAdapter,
    )


# --- G23: Stop really aborts ---------------------------------------------

class ClosingStreamAdapter:
    """Streams slowly and records whether its generator was actually
    closed (GeneratorExit) and how many chunks it got out. A Stop
    that only hid the UI would let all chunks through."""

    def __init__(self, chunks=12, delay=0.05):
        self.total = chunks
        self.delay = delay
        self.chunks_sent = 0
        self.closed = False

    def is_available(self) -> bool:
        return True

    def list_models(self) -> list[dict]:
        return [{"name": "qwen3:8b"}]

    def ps(self) -> list[dict]:
        return []

    async def achat_stream(self, messages, tools=None, model=None):
        try:
            content = ""
            for i in range(self.total):
                await asyncio.sleep(self.delay)
                content += f"tok{i} "
                self.chunks_sent += 1
                yield {"role": "assistant", "content": content,
                       "tool_calls": [], "done": i == self.total - 1}
        finally:
            # Runs on GeneratorExit (aclose / task cancel) too — that
            # is the proof the generate was stopped, not finished.
            self.closed = True

    async def achat(self, messages, tools=None, model=None):
        return {"role": "assistant", "content": "unused"}


def test_stop_aborts_streaming_generate(tmp_path):
    """G23: Stop mid-generation closes the adapter's stream, stops
    the chunks, and records the upstream close — the generate does
    not run to the end behind the hidden UI."""
    adapter = ClosingStreamAdapter(chunks=12, delay=0.05)
    client = _client(tmp_path, adapter)
    run = client.post("/api/chat", json={"message": "count slowly"}).json()
    # Wait until the first tokens are actually flowing.
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        state = client.get(f"/api/chat/runs/{run['run_id']}").json()
        if (state.get("partial_reply") or "").count("tok") >= 2:
            break
        time.sleep(0.05)
    assert (state.get("partial_reply") or "").count("tok") >= 2
    stopped = client.post(f"/api/chat/runs/{run['run_id']}/stop").json()
    assert stopped["stopped"] is True
    final = _wait_for(client, run["run_id"], "cancelled", timeout=10)
    # The proof: the generator was closed, it did NOT emit all 12
    # chunks, and the run records the upstream close.
    assert adapter.closed is True
    assert adapter.chunks_sent < adapter.total
    assert adapter.chunks_sent <= 6
    assert final.get("upstream_closed_ms") is not None
    assert final.get("partial_reply")
    history = client.get(
        f"/api/conversations/{final['conversation_id']}").json()
    assert history["messages"][-1]["content"].endswith(CANCELLED_MARKER)


def test_stop_closes_ollama_http_stream(tmp_path):
    """G23 at the HTTP level: the real OllamaAdapter against a fake
    Ollama that streams slowly. Stop must close the HTTP connection
    — the fake server sees the disconnect and stops writing chunks.
    If Stop only hid the UI, all 20 chunks would be written."""
    chunks = tuple(f"tok{i} " for i in range(20))
    with FakeOllama(chunks=chunks, chunk_delay=0.1) as fake:
        adapter = OllamaAdapter(Settings(
            data_dir=tmp_path, ollama_url=fake.url))
        client = _client(tmp_path, adapter)
        run = client.post("/api/chat",
                          json={"message": "count slowly"}).json()
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            state = client.get(f"/api/chat/runs/{run['run_id']}").json()
            if (state.get("partial_reply") or "").count("tok") >= 2:
                break
            time.sleep(0.05)
        assert (state.get("partial_reply") or "").count("tok") >= 2
        stopped = client.post(f"/api/chat/runs/{run['run_id']}/stop").json()
        assert stopped["stopped"] is True
        final = _wait_for(client, run["run_id"], "cancelled", timeout=10)
        # Give the fake server a beat to notice the closed socket.
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline and not fake.disconnected:
            time.sleep(0.05)
        assert fake.disconnected is True
        assert fake.chunks_written < len(chunks)
        assert final.get("upstream_closed_ms") is not None


# --- G25: the real Qwen tokenizer -----------------------------------------

def _tiny_tokenizer_file(path: Path):
    """A small real BPE tokenizer saved as tokenizer-qwen3.json.
    It proves the file-loading + exact-count wiring without a
    network; the REAL Qwen counts are proven by the download test
    below (skipped when Hugging Face is unreachable)."""
    from tokenizers import Tokenizer, models, pre_tokenizers, trainers

    tok = Tokenizer(models.BPE())
    tok.pre_tokenizer = pre_tokenizers.Whitespace()
    trainer = trainers.BpeTrainer(vocab_size=200,
                                  special_tokens=["[UNK]"])
    tok.train_from_iterator(
        ["Hello world. This is a test of the tokenizer. " * 20,
         "The quick brown fox jumps over the lazy dog. " * 20],
        trainer)
    tok.save(str(path))
    return tok


def test_token_counter_uses_real_tokenizer_when_file_present(tmp_path):
    tok = _tiny_tokenizer_file(tmp_path / "tokenizer-qwen3.json")
    counter = tokenizer.get_counter(tmp_path, "qwen3:8b")
    assert counter.exact is True
    assert counter.name == "qwen3"
    assert counter.count("Hello world") == len(
        tok.encode("Hello world").ids)
    assert counter.count("") == 0
    # The count differs from the chars/4 guess on real text.
    text = "The quick brown fox jumps over the lazy dog. " * 10
    assert counter.count(text) != max(1, len(text) // 4)


def test_token_counter_falls_back_to_estimate(tmp_path):
    # No file, no network in this env: the background download fails
    # fast and the counter is the estimate — never a crash, never a
    # wait on a turn.
    counter = tokenizer.get_counter(tmp_path, "qwen3:8b")
    assert counter.exact is False
    assert counter.name == "estimate"
    text = "The quick brown fox jumps over the lazy dog. " * 10
    assert counter.count(text) == max(1, len(text) // 4)
    # A non-Qwen model gets the estimate even when a file exists.
    _tiny_tokenizer_file(tmp_path / "tokenizer-qwen3.json")
    other = tokenizer.get_counter(tmp_path, "llama3:8b")
    assert other.exact is False


def test_tokenizer_counts_match_real_qwen(tmp_path):
    """The real Qwen3-8B tokenizer: 'Hello world' is 2 tokens, and
    a long sentence counts what the tokenizer says — not chars/4.
    Downloads the 11 MB file in the background; skipped when
    Hugging Face is unreachable (this suite runs with proxy vars
    cleared, so it skips here and runs where there is a network)."""
    counter = tokenizer.get_counter(tmp_path, "qwen3:8b")
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        counter = tokenizer.get_counter(tmp_path, "qwen3:8b")
        if counter.exact:
            break
        time.sleep(1)
    if not counter.exact:
        pytest.skip("Hugging Face unreachable — real-tokenizer "
                    "counts not verified in this run")
    assert counter.count("Hello world") == 2
    text = "The quick brown fox jumps over the lazy dog. " * 10
    assert counter.count(text) == 101
    assert counter.count(text) != max(1, len(text) // 4)


def test_agent_turn_reports_real_tokenizer(tmp_path):
    _tiny_tokenizer_file(tmp_path / "tokenizer-qwen3.json")
    client = _client(tmp_path, StreamAdapter())
    run = client.post("/api/chat", json={"message": "hello"}).json()
    final = _wait_for(client, run["run_id"], "done", timeout=10)
    usage = final["result"]["context"]
    assert usage["tokenizer"] == "qwen3"
    assert usage["exact"] is True


# --- G28: num_ctx per model -------------------------------------------------

def test_num_ctx_for_tiers_and_overrides():
    s = Settings()
    assert s.num_ctx_for("qwen3:8b") == 8192
    assert s.num_ctx_for("qwen3:1.7b") == 32768
    assert s.num_ctx_for("qwen3:14b") == 4096
    assert s.num_ctx_for("qwen3:32b") == 4096
    assert s.num_ctx_for("unknown-model") == 8192
    assert s.num_ctx_for("qwen3:8b", "8.19B") == 8192
    assert s.num_ctx_for("qwen3:1.7b", "1.72B") == 32768
    # Overrides beat the tiers; a family prefix covers its quants.
    s2 = Settings(model_num_ctx={"qwen3:8b": 4096})
    assert s2.num_ctx_for("qwen3:8b") == 4096
    assert s2.num_ctx_for("qwen3:4b") == 8192
    s3 = Settings(model_num_ctx={"qwen3": 2048})
    assert s3.num_ctx_for("qwen3:8b") == 2048
    # An explicitly set global window beats the tiers too.
    s4 = Settings(num_ctx=2048, num_ctx_explicit=True)
    assert s4.num_ctx_for("qwen3:1.7b") == 2048


def test_model_num_ctx_env(monkeypatch):
    monkeypatch.setenv("ORA_DOT_MODEL_NUM_CTX", '{"qwen3:8b": 4096}')
    s = Settings.from_env()
    assert s.model_num_ctx == {"qwen3:8b": 4096}
    assert s.num_ctx_for("qwen3:8b") == 4096
    monkeypatch.setenv("ORA_DOT_MODEL_NUM_CTX", "not json")
    assert Settings.from_env().model_num_ctx == {}
    monkeypatch.setenv("ORA_DOT_NUM_CTX", "4096")
    s = Settings.from_env()
    assert s.num_ctx == 4096 and s.num_ctx_explicit is True
    assert s.num_ctx_for("qwen3:1.7b") == 4096


class DetailsAdapter(StreamAdapter):
    """list_models with Ollama-style details.parameter_size."""

    def list_models(self) -> list[dict]:
        return [
            {"name": "qwen3:8b",
             "details": {"parameter_size": "8.19B"}},
            {"name": "qwen3:1.7b",
             "details": {"parameter_size": "1.72B"}},
        ]


def test_models_endpoint_reports_per_model_num_ctx(tmp_path):
    client = _client(tmp_path, DetailsAdapter())
    models = client.get("/api/models").json()["models"]
    by_name = {m["name"]: m for m in models}
    assert by_name["qwen3:8b"]["num_ctx"] == 8192
    assert by_name["qwen3:1.7b"]["num_ctx"] == 32768
    assert by_name["qwen3:8b"]["parameter_size"] == "8.19B"


def test_stream_payload_uses_per_model_num_ctx(tmp_path):
    with FakeOllama() as fake:
        adapter = OllamaAdapter(Settings(
            data_dir=tmp_path, ollama_url=fake.url, model="qwen3:1.7b"))

        async def one():
            async for _ in adapter.achat_stream(
                    [{"role": "user", "content": "hi"}]):
                pass

        asyncio.run(one())
    assert fake.requests[0]["options"]["num_ctx"] == 32768
    assert fake.requests[0]["model"] == "qwen3:1.7b"


def test_agent_turn_uses_per_model_budget(tmp_path):
    # The fake must list the model it claims to run: in production
    # the configured model is always in Ollama's installed list
    # (select refuses anything else), and the per-run resolver falls
    # back to qwen3:8b for a model that is not installed.
    class OneSevenBAdapter(StreamAdapter):
        def list_models(self) -> list[dict]:
            return [{"name": "qwen3:8b"}, {"name": "qwen3:1.7b"}]

    adapter = OneSevenBAdapter()
    client = _client(tmp_path, adapter)
    client.app.state.settings.model = "qwen3:1.7b"
    client.app.state.adapter.model = "qwen3:1.7b"
    run = client.post("/api/chat", json={"message": "hello"}).json()
    final = _wait_for(client, run["run_id"], "done", timeout=10)
    assert final["result"]["context"]["limit_tokens"] == 32768


# --- G26: context-overflow guard -------------------------------------------

class RecordingAdapter(StreamAdapter):
    """Records whether any model call happened at all."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.called = False

    async def achat_stream(self, messages, tools=None, model=None):
        self.called = True
        async for chunk in super().achat_stream(messages, tools, model):
            yield chunk


def test_single_too_long_message_rejected_before_model_call(tmp_path):
    adapter = RecordingAdapter()
    client = _client(tmp_path, adapter)
    long_message = "word " * 25000  # ~31k estimated tokens, window 8192
    run = client.post("/api/chat", json={"message": long_message}).json()
    final = _wait_for(client, run["run_id"], "done", timeout=10)
    # The model was never called — Ollama would have silently
    # truncated this prompt past its loaded context.
    assert adapter.called is False
    result = final["result"]
    assert result["status"] == "failed"
    assert result["failure"]["kind"] == "message_too_long"
    assert "too long" in result["failure"]["title"]
    assert result["failure"]["safe"]
    # The rejection is saved in history, plainly; the user message
    # is still there too.
    history = client.get(
        f"/api/conversations/{final['conversation_id']}").json()
    assert history["messages"][0]["content"] == long_message
    assert "too long" in history["messages"][-1]["content"]


def test_overflow_guard_summarises_before_the_model_call(tmp_path):
    """G26: a chat that overflows gets its dropped turns summarised
    SYNCHRONOUSLY, so the first model call already carries the
    summary — not silently dropped, not summarised only afterwards."""
    adapter = StreamAdapter()
    client = _client(tmp_path, adapter)
    db = Database(tmp_path / "test.sqlite3")
    cid = agent.ensure_conversation(db, None, "first question")
    for i in range(40):
        agent.save_message(db, cid, "user", f"question {i}")
        agent.save_message(db, cid, "assistant", f"answer {i}")
    run = client.post("/api/chat", json={
        "message": "one more", "conversation_id": cid}).json()
    final = _wait_for(client, run["run_id"], "done", timeout=10)
    assert final["result"]["status"] == "ok"
    # The FIRST model call already had the summary as a second
    # system message — the guard ran before the send, not after.
    first_call = adapter.seen_messages
    system_texts = [m["content"] for m in first_call
                    if m["role"] == "system"]
    assert len(system_texts) == 2
    assert "summarised" in system_texts[1]
    assert "things happened" in system_texts[1]
    assert context.get_summary(db, cid) == "summary: things happened"


# --- spec 18: tool-call trace -----------------------------------------------

def test_trace_label_masks_secrets():
    assert trace.label_for("read_file", {"path": "invoice.pdf"}) == (
        "Reading `invoice.pdf`")
    assert trace.label_for("search_documents", {"query": "rent"}) == (
        "Searching documents for `rent`")
    shell = trace.label_for(
        "shell", {"command": "curl --token abc123 https://x"})
    assert shell == "Running `curl`"
    assert "abc123" not in shell
    assert trace.label_for("gui_type", {"text": "hunter2"}) == "Typing"
    fill = trace.label_for("browser_fill", {"selector": "#pw",
                                           "value": "hunter2"})
    assert fill == "Filling in `#pw`"
    assert "hunter2" not in fill
    assert trace.label_for("delete_file", {"path": "a.txt"}) == (
        "Deleting `a.txt`")
    assert trace.label_for("no_such_tool", {}) == "Running `no_such_tool`"


class ToolCallStreamAdapter:
    """First model call asks for tools; the second call answers."""

    def __init__(self, calls):
        self.calls = calls
        self.n = 0
        self.seen_messages = None

    def is_available(self) -> bool:
        return True

    def list_models(self) -> list[dict]:
        return [{"name": "qwen3:8b"}]

    def ps(self) -> list[dict]:
        return []

    async def achat_stream(self, messages, tools=None, model=None):
        self.seen_messages = messages
        self.n += 1
        if self.n == 1:
            yield {"role": "assistant", "content": "",
                   "tool_calls": [
                       {"id": f"call-{i}", "type": "function",
                        "function": {"name": name, "arguments": args}}
                       for i, (name, args) in enumerate(self.calls)],
                   "done": False}
            return
        yield {"role": "assistant", "content": "Done — checked.",
               "tool_calls": [], "done": True}

    async def achat(self, messages, tools=None, model=None):
        return {"role": "assistant", "content": "summary: things happened"}


def test_tool_trace_records_calls_live(tmp_path):
    (tmp_path / "invoice.pdf").write_text("rent is due", encoding="utf-8")
    adapter = ToolCallStreamAdapter([
        ("read_file", {"path": "invoice.pdf"}),
        ("shell", {"command": "echo --token abc123"}),
        ("read_file", {"path": "missing.pdf"}),
    ])
    client = _client(tmp_path, adapter)
    run = client.post("/api/chat", json={
        "message": "examine the files"}).json()
    final = _wait_for(client, run["run_id"], "done", timeout=10)
    assert final["result"]["status"] == "ok"
    trace_entries = final["tool_trace"]
    assert [e["label"] for e in trace_entries] == [
        "Reading `invoice.pdf`",
        "Running `echo`",
        "Reading `missing.pdf`",
    ]
    assert [e["status"] for e in trace_entries] == [
        "done", "failed", "failed"]
    # The shell call did not run: a shell command is a change, and
    # the v2 gate holds it for approval — the trace marks it failed
    # (red tick + Retry in the UI) instead of pretending it ran.
    assert "approval" in (trace_entries[1]["error"] or "")
    assert trace_entries[2]["error"]
    # No secret in the TRACE itself. (The run result's actions and
    # pending approvals still carry the raw args — the model needs
    # them back and the approval card must show the exact action to
    # the user. The trace is the user-facing line, and it never
    # carries a secret.)
    assert "abc123" not in json.dumps(final["tool_trace"])


def test_sse_delivers_tool_trace(tmp_path):
    (tmp_path / "invoice.pdf").write_text("rent is due", encoding="utf-8")
    adapter = ToolCallStreamAdapter([
        ("read_file", {"path": "invoice.pdf"}),
    ])
    client = _client(tmp_path, adapter)
    run = client.post("/api/chat", json={
        "message": "examine the files"}).json()
    seen: list[list[dict]] = []
    deadline = time.monotonic() + 10
    with client.stream("GET",
                       f"/api/chat/runs/{run['run_id']}/stream") as resp:
        assert resp.status_code == 200, resp.text
        for line in resp.iter_lines():
            if time.monotonic() > deadline:
                raise AssertionError("SSE stream never finished")
            if not line.startswith("data:"):
                continue
            event = json.loads(line[5:].strip())
            if event["type"] == "tool":
                seen.append(event["trace"])
            elif event["type"] == "done":
                break
    assert seen, "no tool event arrived on the stream"
    assert seen[-1][0]["label"] == "Reading `invoice.pdf`"
    assert seen[-1][0]["status"] == "done"


# --- spec 8 / spec 20: structured failures ----------------------------------

class RaisingStreamAdapter:
    """achat_stream raises the given OllamaError, like a dead model."""

    def __init__(self, error: str):
        self.error = error

    def is_available(self) -> bool:
        return True

    def list_models(self) -> list[dict]:
        return [{"name": "qwen3:8b"}]

    def ps(self) -> list[dict]:
        return []

    async def achat_stream(self, messages, tools=None, model=None):
        raise OllamaError(self.error)
        yield  # noqa: unreachable — makes this an async generator

    async def achat(self, messages, tools=None, model=None):
        raise OllamaError(self.error)


def test_ollama_down_turn_returns_structured_failure(tmp_path):
    adapter = RaisingStreamAdapter(
        "cannot reach Ollama at http://localhost:11434: refused")
    client = _client(tmp_path, adapter)
    run = client.post("/api/chat", json={"message": "hello"}).json()
    final = _wait_for(client, run["run_id"], "done", timeout=10)
    result = final["result"]
    assert result["status"] == "failed"
    failure = result["failure"]
    assert failure["kind"] == "ollama_down"
    assert "localhost:11434" in failure["title"]
    assert failure["safe"]
    # The plain reply is still saved in history, honestly.
    history = client.get(
        f"/api/conversations/{final['conversation_id']}").json()
    assert "could not reach" in history["messages"][-1]["content"]


def test_model_timeout_is_its_own_failure_kind(tmp_path):
    adapter = RaisingStreamAdapter("Ollama chat timed out after 120s")
    client = _client(tmp_path, adapter)
    run = client.post("/api/chat", json={"message": "hello"}).json()
    final = _wait_for(client, run["run_id"], "done", timeout=10)
    assert final["result"]["failure"]["kind"] == "model_timeout"


def test_run_error_keeps_plain_error_text(tmp_path):
    class BoomAdapter(StreamAdapter):
        async def achat_stream(self, messages, tools=None, model=None):
            raise RuntimeError("boom")
            yield

    client = _client(tmp_path, BoomAdapter())
    run = client.post("/api/chat", json={"message": "hello"}).json()
    final = _wait_for(client, run["run_id"], "error", timeout=10)
    assert final["error"] == "boom"
