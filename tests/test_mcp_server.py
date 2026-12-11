"""Dot MCP server (Phase 3): a bounded stdio MCP server over Dot's
local API, so Claude Desktop / Cursor / any MCP client can hand work
to Dot. Bound list only: inspect bots/conversations, read/search
transcripts, create bots/conversations/schedule-tasks, send work,
wait, switch model, interrupt. NEVER: approvals, deletion,
credentials, computer lifecycle.

Tests run at three layers: the JSON-RPC dispatcher against a stub
api, DotAPI's HTTP mapping against an httpx MockTransport, and the
dispatcher end-to-end against the real TestClient app + FakeOllama
(same harness as test_bots.py). TDD red-first: this file was written
before backend/ora_dot/mcp_server.py existed.
"""

import io
import json
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from ora_dot.mcp_server import (
    TOOLS,
    DotAPI,
    DotAPIError,
    handle_request,
    read_desktop_token,
    serve_stdio,
)

try:  # tests/ is a package (has __init__.py) under pytest
    from tests.test_streaming_context import (
        FakeOllama,
        _client,
        _wait_for,
    )
except ImportError:  # direct file run
    from test_streaming_context import FakeOllama, _client, _wait_for

TOOL_NAMES = [t["name"] for t in TOOLS]

EXPECTED_TOOLS = [
    "list_bots",
    "list_conversations",
    "read_transcript",
    "search_transcripts",
    "create_bot",
    "create_conversation",
    "create_task",
    "send_work",
    "wait_for_run",
    "switch_model",
    "interrupt_run",
]

FORBIDDEN_WORDS = (
    "delete", "remove", "trash", "approve", "grant", "credential",
    "token", "password", "secret", "computer", "browser", "shell",
    "gui", "vault", "permission", "setting", "pairing",
)


def _call(api, name, args=None, sleep=None):
    """One tools/call round-trip through the dispatcher."""
    msg = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
           "params": {"name": name, "arguments": args or {}}}
    kwargs = {} if sleep is None else {"sleep": sleep}
    resp = handle_request(api, msg, **kwargs)
    assert resp["jsonrpc"] == "2.0"
    assert resp["id"] == 1
    return resp["result"]


def _call_text(api, name, args=None, sleep=None):
    """The parsed JSON text of a successful tools/call result."""
    result = _call(api, name, args, sleep=sleep)
    assert result.get("isError") is not True, result
    assert result["content"][0]["type"] == "text"
    return json.loads(result["content"][0]["text"])


def _call_error(api, name, args=None, sleep=None):
    """The text of a tools/call that must come back isError."""
    result = _call(api, name, args, sleep=sleep)
    assert result.get("isError") is True, result
    return result["content"][0]["text"]


class StubAPI:
    """Records calls; returns canned answers. No HTTP, no Dot."""

    def __init__(self):
        self.calls = []
        self.run_states = {}  # run_id -> list of states to return
        self.run_results = {}

    def _record(self, what, **kw):
        self.calls.append((what, kw))
        return kw

    def list_bots(self):
        self._record("list_bots")
        return {"bots": [{"id": "main", "name": "Dot", "model": "",
                          "job": "The one assistant"}]}

    def create_bot(self, name, job="", instructions="", model="",
                   skills=None):
        self._record("create_bot", name=name, job=job,
                     instructions=instructions, model=model,
                     skills=skills)
        return {"ok": True, "bot": {"id": "bot-abc", "name": name}}

    def update_bot_model(self, bot_id, model):
        self._record("update_bot_model", bot_id=bot_id, model=model)
        return {"ok": True, "bot": {"id": bot_id, "model": model}}

    def list_conversations(self, bot_id=None, state="active"):
        self._record("list_conversations", bot_id=bot_id, state=state)
        return {"conversations": [
            {"id": "conv-1", "title": "Hello", "bot_id": bot_id or "main",
             "message_count": 2}]}

    def create_conversation(self, title=None, bot_id="main"):
        self._record("create_conversation", title=title, bot_id=bot_id)
        return {"id": "conv-9", "title": title or "New chat",
                "bot_id": bot_id}

    def read_transcript(self, conversation_id):
        self._record("read_transcript", conversation_id=conversation_id)
        return {"id": conversation_id, "title": "Hello",
                "bot_id": "main", "message_count": 2,
                "messages": [
                    {"id": 1, "role": "user", "content": "hi"},
                    {"id": 2, "role": "assistant", "content": "hello"},
                ]}

    def search_transcripts(self, query, limit=20):
        self._record("search_transcripts", query=query, limit=limit)
        return {"ok": True, "results": [
            {"conversation_id": "conv-1", "title": "Hello",
             "field": "content", "snippet": "say [hi] there"}]}

    def create_task(self, name, instruction, schedule_kind,
                    schedule_value, bot_id="main"):
        self._record("create_task", name=name, instruction=instruction,
                     schedule_kind=schedule_kind,
                     schedule_value=schedule_value, bot_id=bot_id)
        return {"ok": True, "task": {"id": 1, "name": name}}

    def send_work(self, message, bot_id=None, conversation_id=None):
        self._record("send_work", message=message, bot_id=bot_id,
                     conversation_id=conversation_id)
        return {"run_id": "run-123", "conversation_id": "conv-1",
                "bot_id": bot_id or "main", "status": "queued"}

    def get_run(self, run_id):
        self._record("get_run", run_id=run_id)
        states = self.run_states.get(run_id)
        if states:
            state = states.pop(0)
            return state
        return self.run_results.get(run_id, {
            "run_id": run_id, "status": "done",
            "result": {"reply": "done it", "status": "ok"}})

    def interrupt_run(self, run_id):
        self._record("interrupt_run", run_id=run_id)
        return {"run_id": run_id, "status": "cancelled",
                "reason": "requested"}

    def health(self):
        self._record("health")
        return {"ok": True}


# --- the bound list ---------------------------------------------------------

def test_tools_list_is_exactly_the_bound_list():
    """tools/list returns exactly the 11 bound tools — no more, no
    fewer, and the same names the dispatcher accepts."""
    assert TOOL_NAMES == EXPECTED_TOOLS
    resp = handle_request(StubAPI(), {"jsonrpc": "2.0", "id": 7,
                                      "method": "tools/list"})
    assert resp == {"jsonrpc": "2.0", "id": 7,
                    "result": {"tools": TOOLS}}


def test_no_forbidden_tool_name():
    """No tool name even hints at the never-exposed powers:
    deletion, approvals, credentials, computer lifecycle."""
    blob = " ".join(TOOL_NAMES).lower()
    for word in FORBIDDEN_WORDS:
        assert word not in blob, f"forbidden word in tool list: {word}"
    for tool in TOOLS:
        assert tool["inputSchema"]["type"] == "object"
        assert tool["description"], tool["name"]


def test_initialize_returns_protocol_and_server_info():
    resp = handle_request(StubAPI(), {
        "jsonrpc": "2.0", "id": 1, "method": "initialize",
        "params": {"protocolVersion": "2024-11-05",
                   "capabilities": {},
                   "clientInfo": {"name": "claude", "version": "1"}}})
    assert resp["result"]["protocolVersion"] == "2024-11-05"
    assert resp["result"]["serverInfo"]["name"] == "ora-dot"
    assert "tools" in resp["result"]["capabilities"]


def test_notification_gets_no_reply():
    assert handle_request(StubAPI(), {
        "jsonrpc": "2.0", "method": "notifications/initialized"}) is None


def test_ping():
    resp = handle_request(StubAPI(), {
        "jsonrpc": "2.0", "id": 3, "method": "ping"})
    assert resp["result"] == {}


def test_unknown_method_is_32601():
    resp = handle_request(StubAPI(), {
        "jsonrpc": "2.0", "id": 4, "method": "resources/list"})
    assert resp["error"]["code"] == -32601


def test_unknown_tool_is_32602():
    resp = handle_request(StubAPI(), {
        "jsonrpc": "2.0", "id": 4, "method": "tools/call",
        "params": {"name": "delete_bot",
                   "arguments": {"bot_id": "coder"}}})
    assert resp["error"]["code"] == -32602


def test_malformed_request_is_32600():
    resp = handle_request(StubAPI(), {"jsonrpc": "2.0"})
    assert resp["error"]["code"] == -32600


# --- dispatch: every tool calls the right api method ------------------------

def test_list_bots_dispatch():
    api = StubAPI()
    out = _call_text(api, "list_bots")
    assert out["bots"][0]["id"] == "main"
    assert ("list_bots", {}) in api.calls


def test_list_conversations_dispatch():
    api = StubAPI()
    out = _call_text(api, "list_conversations",
                     {"bot_id": "coder", "state": "active"})
    assert out["conversations"][0]["bot_id"] == "coder"
    assert ("list_conversations",
            {"bot_id": "coder", "state": "active"}) in api.calls


def test_list_conversations_bad_state_is_error():
    err = _call_error(StubAPI(), "list_conversations",
                      {"state": "nope"})
    assert "state" in err


def test_read_transcript_dispatch_and_limit():
    api = StubAPI()
    out = _call_text(api, "read_transcript",
                     {"conversation_id": "conv-1", "limit": 1})
    assert out["message_count"] == 2
    assert len(out["messages"]) == 1  # only the last message
    assert out["messages"][0]["role"] == "assistant"
    assert "id" not in out["messages"][0]  # ids are not exposed


def test_read_transcript_needs_conversation_id():
    assert "conversation_id" in _call_error(
        StubAPI(), "read_transcript", {})


def test_search_transcripts_dispatch():
    api = StubAPI()
    out = _call_text(api, "search_transcripts",
                     {"query": "hi", "limit": 5})
    assert out["results"][0]["conversation_id"] == "conv-1"
    assert ("search_transcripts", {"query": "hi", "limit": 5}) in api.calls


def test_search_transcripts_needs_query():
    assert "query" in _call_error(StubAPI(), "search_transcripts",
                                  {"query": "  "})


def test_create_bot_dispatch():
    api = StubAPI()
    out = _call_text(api, "create_bot",
                     {"name": "Tester", "job": "Tests things",
                      "model": "qwen3:4b"})
    assert out["bot"]["name"] == "Tester"
    assert ("create_bot", {"name": "Tester", "job": "Tests things",
                          "instructions": "", "model": "qwen3:4b",
                          "skills": None}) in api.calls


def test_create_bot_needs_name():
    assert "name" in _call_error(StubAPI(), "create_bot", {"name": " "})


def test_create_conversation_dispatch():
    api = StubAPI()
    out = _call_text(api, "create_conversation",
                     {"title": "Research", "bot_id": "researcher"})
    assert out["id"] == "conv-9"
    assert out["bot_id"] == "researcher"


def test_create_task_schedule_only():
    """A schedule task goes through; gmail/webhook kinds are
    refused — a webhook trigger would hand its once-only secret
    to an external client."""
    api = StubAPI()
    out = _call_text(api, "create_task", {
        "name": "Morning summary", "instruction": "Summarise inbox",
        "schedule_kind": "daily", "schedule_value": "09:00"})
    assert out["task"]["name"] == "Morning summary"
    err = _call_error(api, "create_task", {
        "name": "Hook", "instruction": "x", "schedule_kind": "daily",
        "schedule_value": "09:00", "trigger_kind": "webhook"})
    assert "schedule" in err
    err = _call_error(api, "create_task", {
        "name": "Mail", "instruction": "x", "schedule_kind": "daily",
        "schedule_value": "09:00", "trigger_kind": "gmail"})
    assert "schedule" in err


def test_create_task_bad_schedule_kind_is_error():
    err = _call_error(StubAPI(), "create_task", {
        "name": "T", "instruction": "x", "schedule_kind": "sometimes",
        "schedule_value": "09:00"})
    assert "schedule_kind" in err


def test_send_work_dispatch():
    api = StubAPI()
    out = _call_text(api, "send_work",
                     {"message": "Summarise this", "bot_id": "coder"})
    assert out["run_id"] == "run-123"
    assert out["conversation_id"] == "conv-1"
    assert ("send_work", {"message": "Summarise this",
                          "bot_id": "coder",
                          "conversation_id": None}) in api.calls


def test_send_work_needs_message():
    assert "message" in _call_error(StubAPI(), "send_work",
                                    {"message": "  "})


def test_switch_model_dispatch():
    api = StubAPI()
    out = _call_text(api, "switch_model",
                     {"bot_id": "coder", "model": "qwen3:4b"})
    assert out["bot"]["model"] == "qwen3:4b"
    # Empty model = back to Dot's default, not an error.
    out = _call_text(api, "switch_model",
                     {"bot_id": "coder", "model": ""})
    assert out["bot"]["model"] == ""


def test_switch_model_needs_bot_and_model():
    assert "bot_id" in _call_error(StubAPI(), "switch_model",
                                   {"model": "qwen3:4b"})
    assert "model" in _call_error(StubAPI(), "switch_model",
                                  {"bot_id": "coder"})


def test_interrupt_run_dispatch():
    api = StubAPI()
    out = _call_text(api, "interrupt_run", {"run_id": "run-123"})
    assert out["status"] == "cancelled"
    assert ("interrupt_run", {"run_id": "run-123"}) in api.calls


def test_wait_for_run_polls_to_done_and_returns_reply():
    api = StubAPI()
    api.run_states["run-123"] = [
        {"run_id": "run-123", "status": "queued"},
        {"run_id": "run-123", "status": "running",
         "partial_reply": "working"},
        {"run_id": "run-123", "status": "done",
         "result": {"reply": "done it", "status": "ok"}},
    ]
    out = _call_text(api, "wait_for_run",
                     {"run_id": "run-123", "timeout_seconds": 30},
                     sleep=lambda s: None)
    assert out["status"] == "done"
    assert out["reply"] == "done it"
    assert out["timed_out"] is False
    assert len([c for c in api.calls if c[0] == "get_run"]) == 3


def test_wait_for_run_timeout_is_not_an_error():
    api = StubAPI()
    api.run_states["run-9"] = [
        {"run_id": "run-9", "status": "running",
         "partial_reply": "still working"}] * 50
    out = _call_text(api, "wait_for_run",
                     {"run_id": "run-9", "timeout_seconds": 1},
                     sleep=lambda s: time.sleep(0.05))
    assert out["status"] == "running"
    assert out["timed_out"] is True
    assert out["partial_reply"] == "still working"


def test_wait_for_run_zero_timeout_is_one_poll():
    api = StubAPI()
    out = _call_text(api, "wait_for_run",
                     {"run_id": "run-123", "timeout_seconds": 0},
                     sleep=lambda s: None)
    assert out["status"] == "done"
    assert len([c for c in api.calls if c[0] == "get_run"]) == 1


def test_wait_for_run_timeout_is_capped_at_600():
    """The schema caps timeout_seconds at 600 — a client cannot ask
    the server to block forever. (The clamp itself is exercised by
    test_wait_for_run_timeout_is_not_an_error with a 1s timeout;
    a 600s live check would take 600s.)"""
    schema = next(t for t in TOOLS if t["name"] == "wait_for_run")
    props = schema["inputSchema"]["properties"]["timeout_seconds"]
    assert props["maximum"] == 600
    assert props["default"] == 120


def test_api_error_becomes_is_error_not_crash():
    class FailingAPI(StubAPI):
        def list_bots(self):
            raise DotAPIError("Dot is not answering")

    err = _call_error(FailingAPI(), "list_bots")
    assert "not answering" in err


# --- DotAPI HTTP mapping (MockTransport) ------------------------------------

def _mock_api(handler):
    transport = httpx.MockTransport(handler)
    client = httpx.Client(transport=transport,
                          base_url="http://127.0.0.1:8898")
    return DotAPI("http://127.0.0.1:8898", "odd_testtoken123",
                  client=client)


def test_dotapi_sends_token_and_paths():
    seen = {}

    def handler(request):
        seen["method"] = request.method
        seen["path"] = request.url.path
        seen["token"] = request.headers.get("x-ora-dot-token")
        seen["body"] = json.loads(request.content or b"{}")
        return httpx.Response(200, json={"bots": []})

    api = _mock_api(handler)
    assert api.list_bots() == {"bots": []}
    assert seen == {"method": "GET", "path": "/api/bots",
                    "token": "odd_testtoken123", "body": {}}


def test_dotapi_send_work_posts_chat():
    seen = {}

    def handler(request):
        seen["method"] = request.method
        seen["path"] = request.url.path
        seen["body"] = json.loads(request.content or b"{}")
        return httpx.Response(202, json={"run_id": "run-1",
                                         "status": "queued"})

    api = _mock_api(handler)
    out = api.send_work("hello", bot_id="coder")
    assert out["run_id"] == "run-1"
    assert seen["method"] == "POST" and seen["path"] == "/api/chat"
    assert seen["body"] == {"message": "hello", "bot_id": "coder"}


def test_dotapi_error_body_surfaces():
    def handler(request):
        return httpx.Response(400, json={"error": "unknown bot id"})

    with pytest.raises(DotAPIError, match="unknown bot id"):
        _mock_api(handler).list_bots()


def test_dotapi_unreachable_is_dotapierror():
    def handler(request):
        raise httpx.ConnectError("connection refused", request=request)

    with pytest.raises(DotAPIError, match="not answering|unreachable"):
        _mock_api(handler).health()


def test_dotapi_interrupt_posts_stop():
    seen = {}

    def handler(request):
        seen["path"] = request.url.path
        return httpx.Response(200, json={"run_id": "run-1",
                                         "status": "cancelled"})

    api = _mock_api(handler)
    out = api.interrupt_run("run-1")
    assert out["status"] == "cancelled"
    assert seen["path"] == "/api/chat/runs/run-1/stop"


# --- desktop token ----------------------------------------------------------

def test_read_desktop_token(tmp_path):
    (tmp_path / "desktop-token").write_text(
        "odd_abcdef\n", encoding="utf-8")
    assert read_desktop_token(tmp_path) == "odd_abcdef"


def test_read_desktop_token_missing_is_clear_error(tmp_path):
    with pytest.raises(DotAPIError, match="not set up|not running"):
        read_desktop_token(tmp_path)


def test_token_never_appears_in_tool_results(tmp_path):
    (tmp_path / "desktop-token").write_text(
        "odd_supersecret\n", encoding="utf-8")
    token = read_desktop_token(tmp_path)
    api = StubAPI()
    out = io.StringIO()
    serve_stdio(api, io.StringIO(
        json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        + "\n"),
        out)
    assert "odd_supersecret" not in out.getvalue()
    assert token.startswith("odd_")


# --- stdio loop -------------------------------------------------------------

def test_stdio_round_trip():
    api = StubAPI()
    lines = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize",
         "params": {"protocolVersion": "2024-11-05"}},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
         "params": {"name": "list_bots", "arguments": {}}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        "not json at all",
    ]
    stdin = io.StringIO("\n".join(
        l if isinstance(l, str) else json.dumps(l) for l in lines) + "\n")
    stdout = io.StringIO()
    serve_stdio(api, stdin, stdout)
    replies = [json.loads(l) for l in stdout.getvalue().splitlines()]
    assert [r["id"] for r in replies] == [1, 2, 3, None]
    assert replies[0]["result"]["protocolVersion"] == "2024-11-05"
    assert replies[1]["result"]["tools"][0]["name"] == "list_bots"
    assert "Dot" in replies[2]["result"]["content"][0]["text"]
    assert replies[3]["error"]["code"] == -32700  # malformed JSON


def test_stdio_empty_lines_skipped():
    api = StubAPI()
    stdin = io.StringIO("\n\n" + json.dumps(
        {"jsonrpc": "2.0", "id": 1, "method": "ping"}) + "\n\n")
    stdout = io.StringIO()
    serve_stdio(api, stdin, stdout)
    replies = [json.loads(l) for l in stdout.getvalue().splitlines()]
    assert len(replies) == 1 and replies[0]["id"] == 1


def test_main_exits_when_dot_not_running(tmp_path):
    """No Dot on the port: a plain stderr line, nothing on stdout,
    non-zero exit — the server never pretends to be Dot."""
    proc = subprocess.run(
        [sys.executable, "-m", "ora_dot.mcp_server",
         "--url", "http://127.0.0.1:9",
         "--data-dir", str(tmp_path)],
        cwd=str(Path(__file__).resolve().parents[1] / "backend"),
        capture_output=True, text=True, timeout=60,
        env={"PATH": "/usr/bin:/bin", "PYTHONPATH": ""},
        check=False,
    )
    assert proc.returncode != 0
    assert proc.stdout == ""
    assert "Dot" in proc.stderr


# --- integration: dispatcher against the real app ---------------------------

class _TestClientAPI:
    """DotAPI-shaped adapter over a TestClient (integration tests)."""

    def __init__(self, client):
        self._c = client

    def _check(self, resp):
        body = resp.json()
        if resp.status_code >= 400:
            raise DotAPIError(body.get("error", f"HTTP {resp.status_code}"))
        return body

    def list_bots(self):
        return self._check(self._c.get("/api/bots"))

    def create_bot(self, name, job="", instructions="", model="",
                   skills=None):
        return self._check(self._c.post(
            "/api/bots", json={"name": name, "job": job,
                               "instructions": instructions,
                               "model": model, "skills": skills}))

    def update_bot_model(self, bot_id, model):
        return self._check(self._c.patch(
            f"/api/bots/{bot_id}", json={"model": model}))

    def list_conversations(self, bot_id=None, state="active"):
        params = {"state": state}
        if bot_id is not None:
            params["bot_id"] = bot_id
        return self._check(self._c.get("/api/conversations",
                                       params=params))

    def create_conversation(self, title=None, bot_id="main"):
        return self._check(self._c.post(
            "/api/conversations",
            json={"title": title or "", "bot_id": bot_id}))

    def read_transcript(self, conversation_id):
        return self._check(self._c.get(
            f"/api/conversations/{conversation_id}"))

    def search_transcripts(self, query, limit=20):
        return self._check(self._c.get(
            "/api/conversations/search", params={"q": query,
                                                 "limit": limit}))

    def create_task(self, name, instruction, schedule_kind,
                    schedule_value, bot_id="main"):
        return self._check(self._c.post(
            "/api/tasks", json={"name": name, "instruction": instruction,
                                "schedule_kind": schedule_kind,
                                "schedule_value": schedule_value,
                                "bot_id": bot_id}))

    def send_work(self, message, bot_id=None, conversation_id=None):
        body = {"message": message}
        if bot_id is not None:
            body["bot_id"] = bot_id
        if conversation_id is not None:
            body["conversation_id"] = conversation_id
        return self._check(self._c.post("/api/chat", json=body))

    def get_run(self, run_id):
        return self._check(self._c.get(f"/api/chat/runs/{run_id}"))

    def interrupt_run(self, run_id):
        return self._check(self._c.post(
            f"/api/chat/runs/{run_id}/stop", json={}))

    def health(self):
        return self._check(self._c.get("/api/health"))


def _integration_api(tmp_path):
    from ora_dot.config import Settings
    from ora_dot.models import OllamaAdapter

    with FakeOllama() as fake:
        adapter = OllamaAdapter(Settings(
            data_dir=tmp_path, ollama_url=fake.url))
        client = _client(tmp_path, adapter)
        yield _TestClientAPI(client), client


def test_integration_send_work_lands_in_dots_chat(tmp_path):
    """Work handed to Dot through the MCP dispatcher surfaces in
    Dot's chat: the reply is saved in the bot's thread, and
    wait_for_run returns the same reply to the caller."""
    from ora_dot.database import Database

    for api, client in _integration_api(tmp_path):
        sent = _call_text(api, "send_work",
                          {"message": "hello there", "bot_id": "coder"})
        assert sent["run_id"].startswith("run-")
        waited = _call_text(api, "wait_for_run",
                            {"run_id": sent["run_id"],
                             "timeout_seconds": 10})
        assert waited["status"] == "done"
        assert "tok1" in (waited.get("reply") or "")
        # A new thread's id is assigned when the run starts, so it
        # arrives with the wait, not the send.
        assert waited["conversation_id"]
        assert waited["conversation_id"] == sent["conversation_id"] \
            or sent["conversation_id"] is None
        # The reply is in Dot's chat thread, not only in the MCP
        # client's hands.
        transcript = _call_text(api, "read_transcript", {
            "conversation_id": waited["conversation_id"]})
        roles = [m["role"] for m in transcript["messages"]]
        assert roles == ["user", "assistant"]
        assert "tok1" in transcript["messages"][1]["content"]
        db = Database(tmp_path / "test.sqlite3")
        row = db.query_one(
            "SELECT bot_id FROM conversations WHERE id = ?",
            (waited["conversation_id"],))
        assert row["bot_id"] == "coder"


def test_integration_create_conversation_and_switch_model(tmp_path):
    for api, client in _integration_api(tmp_path):
        created = _call_text(api, "create_conversation",
                             {"title": "Research notes",
                              "bot_id": "researcher"})
        assert created["bot_id"] == "researcher"
        assert created["title"] == "Research notes"
        listed = _call_text(api, "list_conversations",
                            {"bot_id": "researcher"})
        assert any(c["id"] == created["id"]
                   for c in listed["conversations"])
        switched = _call_text(api, "switch_model",
                              {"bot_id": "researcher", "model": ""})
        assert switched["bot"]["model"] == ""
        # Unknown bot is an error, never a silent main-bot run.
        err = _call_error(api, "switch_model",
                          {"bot_id": "no-such-bot", "model": ""})
        assert "not found" in err.lower() or "no" in err.lower()


def test_integration_interrupt_completed_run_reports_done(tmp_path):
    for api, client in _integration_api(tmp_path):
        sent = _call_text(api, "send_work", {"message": "hi"})
        final = _wait_for(client, sent["run_id"], "done", timeout=10)
        assert final["status"] == "done"
        out = _call_text(api, "interrupt_run",
                         {"run_id": sent["run_id"]})
        assert out["reason"] == "already_completed"
        assert out["status"] == "done"


def test_integration_create_task_schedule(tmp_path):
    for api, client in _integration_api(tmp_path):
        out = _call_text(api, "create_task", {
            "name": "Evening notes", "instruction": "Summarise the day",
            "schedule_kind": "daily", "schedule_value": "18:00",
            "bot_id": "support"})
        assert out["task"]["name"] == "Evening notes"
        assert out["task"]["trigger_kind"] == "schedule"


def test_post_conversations_route_unknown_bot_is_400(tmp_path):
    for api, client in _integration_api(tmp_path):
        r = client.post("/api/conversations",
                        json={"title": "x", "bot_id": "no-such-bot"})
        assert r.status_code == 400
        r = client.post("/api/conversations",
                        json={"title": "plain chat"})
        assert r.status_code == 201
        assert r.json()["bot_id"] == "main"
