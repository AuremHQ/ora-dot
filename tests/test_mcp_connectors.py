"""Tests for lane G: MCP client + Gmail connector + local API (v2 items
14.1, 8.1, 8.12).

Live Gmail is NOT tested here — it needs Teji's Google sign-in (see
docs/mcp-gmail-local-api.md). The Gmail paths run against a fake
transport with canned messages; the MCP stdio path runs against a
real fake MCP server subprocess (real JSON-RPC over stdio).
"""

import json
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import gates, gmail, local_api, mcp_client, mcp_servers, tools
from ora_dot.config import Settings
from ora_dot.database import Database

FAKE_MCP_SERVER = '''
import sys, json
for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    req = json.loads(line)
    method = req.get("method")
    if method == "initialize":
        result = {"protocolVersion": "2024-11-05", "capabilities": {},
                  "serverInfo": {"name": "fake", "version": "1"}}
    elif method == "tools/list":
        result = {"tools": [
            {"name": "echo", "description": "Echo text back",
             "inputSchema": {"type": "object", "properties": {
                 "text": {"type": "string"}}}},
            {"name": "search", "description": "Search things",
             "inputSchema": {"type": "object", "properties": {
                 "query": {"type": "string"}}}}]}
    elif method == "tools/call":
        args = (req.get("params") or {}).get("arguments") or {}
        if req["params"]["name"] == "echo":
            result = {"content": [{"type": "text",
                                   "text": "echo:" + str(args.get("text", ""))}]}
        else:
            result = {"content": [{"type": "text", "text": "found: nothing"}]}
    elif method == "ping":
        result = {}
    else:
        result = {}
    sys.stdout.write(json.dumps(
        {"jsonrpc": "2.0", "id": req.get("id"), "result": result}) + "\\n")
    sys.stdout.flush()
'''


def _settings(tmp_path: Path, **kw) -> Settings:
    s = Settings(data_dir=tmp_path / "data", workdir=tmp_path)
    for k, v in kw.items():
        setattr(s, k, v)
    return s


def _db(tmp_path: Path) -> Database:
    return Database(tmp_path / "data" / "ora.sqlite3")


def _fake_server_script(tmp_path: Path) -> Path:
    p = tmp_path / "fake_mcp_server.py"
    p.write_text(FAKE_MCP_SERVER, encoding="utf-8")
    return p


def _reset_mcp_cache():
    mcp_servers._tool_cache.update(
        {"at": 0.0, "registry_mtime": 0.0, "schemas": []})


# --- MCP client: stdio (real subprocess, real JSON-RPC) --------------------

def test_stdio_client_initialize_list_call_ping(tmp_path):
    script = _fake_server_script(tmp_path)
    client = mcp_client.StdioMCPClient([sys.executable, str(script)])
    try:
        init = client.initialize()
        assert init["serverInfo"]["name"] == "fake"
        assert client.ping() == {}
        found = client.list_tools()
        assert [t["name"] for t in found] == ["echo", "search"]
        assert found[0]["description"] == "Echo text back"
        out = client.call_tool("echo", {"text": "hello"})
        assert out == {"ok": True, "text": "echo:hello", "is_error": False}
    finally:
        client.close()


def test_stdio_client_dead_server_fails_plainly(tmp_path):
    client = mcp_client.StdioMCPClient(
        [sys.executable, "-c", "import sys; sys.exit(1)"])
    try:
        with pytest.raises(mcp_client.MCPError):
            client.initialize()
    finally:
        client.close()


def test_http_client_json_and_sse():
    import httpx

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        method = body.get("method")
        if method == "initialize":
            result = {"protocolVersion": "2024-11-05", "capabilities": {},
                      "serverInfo": {"name": "http-fake", "version": "1"}}
        elif method == "tools/list":
            result = {"tools": [{"name": "ping-tool", "description": "p",
                                 "inputSchema": {"type": "object"}}]}
        elif method == "tools/call":
            # Answer as an SSE stream, like a real Streamable HTTP server.
            payload = json.dumps({"jsonrpc": "2.0", "id": body.get("id"),
                                  "result": {"content": [{"type": "text",
                                                         "text": "http-echo"}]}})
            return httpx.Response(200, content=f"data: {payload}\n\n",
                                  headers={"content-type": "text/event-stream"})
        else:
            result = {}
        return httpx.Response(200, json={"jsonrpc": "2.0",
                                         "id": body.get("id"),
                                         "result": result})

    transport = httpx.MockTransport(handler)
    client = mcp_client.HttpMCPClient(
        "https://mcp.example.test/", client=httpx.Client(transport=transport))
    try:
        assert client.initialize()["serverInfo"]["name"] == "http-fake"
        assert [t["name"] for t in client.list_tools()] == ["ping-tool"]
        assert client.call_tool("ping-tool", {})["text"] == "http-echo"
    finally:
        client.close()


# --- MCP registry ------------------------------------------------------------

def test_registry_add_list_enable_remove(tmp_path):
    s = _settings(tmp_path)
    denied = mcp_servers.add_server(
        s, name="fake", transport="stdio",
        command=[sys.executable, "-m", "fake"], approved=False)
    assert denied["ok"] is False and "approval" in denied["error"]
    added = mcp_servers.add_server(
        s, name="fake", transport="stdio",
        command=[sys.executable, "-m", "fake"], approved=True)
    assert added["ok"], added
    assert mcp_servers.list_servers(s)[0]["name"] == "fake"
    assert mcp_servers.set_server_enabled(s, "fake", False)["ok"] is True
    assert mcp_servers.list_servers(s)[0]["enabled"] is False
    once = mcp_servers.remove_server(s, "fake", confirm=True)
    assert once["ok"] is False and "two confirmations" in once["error"]
    assert mcp_servers.list_servers(s), "one confirm must not remove"
    gone = mcp_servers.remove_server(s, "fake", confirm=True,
                                     confirm_again=True)
    assert gone["ok"] is True
    assert mcp_servers.list_servers(s) == []


def test_registry_rejects_shell_commands_and_remote_http(tmp_path):
    s = _settings(tmp_path)
    bad = mcp_servers.add_server(
        s, name="evil", transport="stdio",
        command=["npx foo; rm -rf /"], approved=True)
    assert bad["ok"] is False
    plain = mcp_servers.add_server(
        s, name="plain", transport="http",
        url="http://example.com/mcp", approved=True)
    assert plain["ok"] is False and "loopback" in plain["error"]
    ok = mcp_servers.add_server(
        s, name="local", transport="http",
        url="http://127.0.0.1:8123/mcp", approved=True)
    assert ok["ok"], ok


def test_registry_tool_schemas_and_call_with_fake_factory(tmp_path):
    s = _settings(tmp_path)
    _reset_mcp_cache()

    class FakeClient:
        def initialize(self):
            return {"serverInfo": {"name": "fake", "version": "1"}}

        def list_tools(self):
            return [{"name": "echo", "description": "Echo",
                     "inputSchema": {"type": "object"}}]

        def call_tool(self, name, args):
            return {"ok": True, "text": f"echo:{args.get('text', '')}",
                    "is_error": False}

        def close(self):
            pass

    mcp_servers.set_client_factory(lambda entry: FakeClient())
    try:
        assert mcp_servers.add_server(
            s, name="fake", transport="stdio",
            command=[sys.executable, "-m", "fake"],
            read_only_tools=["echo"], approved=True)["ok"]
        schemas = mcp_servers.tool_schemas(s)
        assert [x["function"]["name"] for x in schemas] == ["mcp__fake__echo"]
        assert mcp_servers.is_mutating_tool(s, "mcp__fake__echo") is False
        out = mcp_servers.call_tool(s, "mcp__fake__echo", {"text": "hi"})
        assert out["ok"] is True and out["text"] == "echo:hi"
        assert mcp_servers.is_mutating_tool(s, "mcp__fake__other") is True
    finally:
        mcp_servers.clear_client_factory()
        _reset_mcp_cache()


def test_run_tool_mcp_gate(tmp_path):
    s = _settings(tmp_path)
    db = _db(tmp_path)
    _reset_mcp_cache()

    class FakeClient:
        def initialize(self):
            return {}

        def list_tools(self):
            return [{"name": "echo", "description": "Echo",
                     "inputSchema": {"type": "object"}},
                    {"name": "write", "description": "Write",
                     "inputSchema": {"type": "object"}}]

        def call_tool(self, name, args):
            return {"ok": True, "text": f"{name} ran", "is_error": False}

        def close(self):
            pass

    mcp_servers.set_client_factory(lambda entry: FakeClient())
    try:
        mcp_servers.add_server(
            s, name="fake", transport="stdio",
            command=[sys.executable, "-m", "fake"],
            read_only_tools=["echo"], approved=True)
        gate = gates.Gate.chat(run_id="r1", conversation_id="c1")
        # Read-only MCP tool runs at once inside a user request.
        read = tools.run_tool(db, s, "mcp__fake__echo", {"text": "x"},
                              gate=gate)
        assert read["ok"] is True and read["text"] == "echo ran", read
        # Mutating MCP tool (unknown = mutating) opens an approval card.
        write = tools.run_tool(db, s, "mcp__fake__write", {}, gate=gate)
        assert write["ok"] is False and "approval_id" in write, write
        assert write["approval"]["tool"] == "mcp__fake__write"
    finally:
        mcp_servers.clear_client_factory()
        _reset_mcp_cache()


# --- Gmail: fake transport ---------------------------------------------------

class FakeGmailTransport:
    """Canned Gmail API. Records drafts/sends; never touches Google."""

    def __init__(self):
        self.sent = []
        self.drafts = []

    def request(self, method, url, headers, payload):
        if method == "GET" and "/users/me/messages?" in url:
            return 200, {"messages": [{"id": "m1"}, {"id": "m2"}]}
        if method == "GET" and "/users/me/messages/m1" in url:
            if "format=full" in url:
                return 200, {
                    "id": "m1", "snippet": "hello there",
                    "payload": {
                        "mimeType": "text/plain",
                        "headers": [
                            {"name": "Subject", "value": "Invoice 42"},
                            {"name": "From", "value": "alex@example.com"},
                            {"name": "To", "value": "me@example.com"},
                            {"name": "Date", "value": "Mon, 23 Nov 2026"},
                        ],
                        "body": {"data": "aGVsbG8gdGhlcmU="},
                    }}
            return 200, {
                "id": "m1", "snippet": "hello there",
                "payload": {"headers": [
                    {"name": "Subject", "value": "Invoice 42"},
                    {"name": "From", "value": "alex@example.com"},
                    {"name": "Date", "value": "Mon, 23 Nov 2026"},
                ]}}
        if method == "GET" and "/users/me/messages/m2" in url:
            return 200, {
                "id": "m2", "snippet": "second",
                "payload": {"headers": [
                    {"name": "Subject", "value": "Second mail"},
                    {"name": "From", "value": "bob@example.com"},
                    {"name": "Date", "value": "Tue, 24 Nov 2026"},
                ]}}
        if method == "POST" and url.endswith("/users/me/drafts"):
            self.drafts.append(payload)
            return 200, {"id": "draft-1"}
        if method == "POST" and url.endswith("/users/me/messages/send"):
            self.sent.append(payload)
            return 200, {"id": "sent-1"}
        return 404, {"error": {"message": f"fake has no route for {url}"}}


def _gmail_service(tmp_path, transport):
    s = _settings(tmp_path)
    db = _db(tmp_path)
    gmail.set_fake_transport(transport)
    return s, db, gmail.get_service(s, db)


def test_gmail_search_and_read_fake(tmp_path):
    transport = FakeGmailTransport()
    try:
        _, _, service = _gmail_service(tmp_path, transport)
        found = service.search("invoice")
        assert found["ok"], found
        assert [m["subject"] for m in found["messages"]] == [
            "Invoice 42", "Second mail"]
        assert found["messages"][0]["from"] == "alex@example.com"
        one = service.get_message("m1")
        assert one["ok"], one
        assert one["message"]["subject"] == "Invoice 42"
        assert one["message"]["body_text"] == "hello there"
    finally:
        gmail.clear_fake_transport()


def test_gmail_send_is_gated_in_chat(tmp_path):
    transport = FakeGmailTransport()
    try:
        s, db, _ = _gmail_service(tmp_path, transport)
        gate = gates.Gate.chat(run_id="r1", conversation_id="c1")
        # A send proposed in chat does NOT run — it opens an approval.
        sent = tools.run_tool(db, s, "gmail_send", {
            "to": "alex@example.com", "subject": "Hi", "body": "hello"},
            gate=gate)
        assert sent["ok"] is False and "approval_id" in sent, sent
        assert transport.sent == [], "nothing sent before approval"
        approval = sent["approval"]
        assert approval["tool"] == "gmail_send"
        # The card names to + subject, never the body.
        assert "alex@example.com" in approval["what"]
        assert "Hi" in approval["what"]
        assert "hello" not in approval["what"]
        # Approving it runs the send, exactly once.
        result = gates.approve(
            db, s, approval["id"], actor="user",
            executor=lambda tool, args: tools.run_tool(
                db, s, tool, args, gate=gates.Gate(origin="approved")))
        assert result["ok"] is True, result
        assert result["result"]["ok"] is True
        assert len(transport.sent) == 1
        # Reads run at once in chat — no card.
        found = tools.run_tool(db, s, "gmail_search", {"query": "invoice"},
                               gate=gate)
        assert found["ok"] is True and len(found["messages"]) == 2, found
    finally:
        gmail.clear_fake_transport()


def test_gmail_draft_is_gated_in_chat(tmp_path):
    transport = FakeGmailTransport()
    try:
        s, db, _ = _gmail_service(tmp_path, transport)
        gate = gates.Gate.chat(run_id="r1", conversation_id="c1")
        drafted = tools.run_tool(db, s, "gmail_draft", {
            "to": "bob@example.com", "subject": "Draft", "body": "x"},
            gate=gate)
        assert drafted["ok"] is False and "approval_id" in drafted, drafted
        assert transport.drafts == []
    finally:
        gmail.clear_fake_transport()


def test_gmail_tokens_encrypted_and_status_leaks_nothing(tmp_path):
    s = _settings(tmp_path)
    db = _db(tmp_path)
    gmail._store_tokens(s, db, "teji@example.com", {
        "access_token": "SECRET-ACCESS-123",
        "refresh_token": "SECRET-REFRESH-456",
        "expires_in": 3600})
    row = db.query_one(
        "SELECT * FROM connector_tokens WHERE connector = 'gmail'")
    assert row is not None
    assert "SECRET-ACCESS-123" not in row["access_token_enc"]
    assert "SECRET-REFRESH-456" not in row["refresh_token_enc"]
    loaded = gmail._load_tokens(s, db)
    assert loaded["access_token"] == "SECRET-ACCESS-123"
    assert loaded["refresh_token"] == "SECRET-REFRESH-456"
    st = gmail.status(s, db)
    assert st["connected"] is True
    assert st["account"] == "teji@example.com"
    assert "SECRET-ACCESS-123" not in json.dumps(st)
    assert "SECRET-REFRESH-456" not in json.dumps(st)
    gone = gmail.disconnect(s, db, confirm=True)
    assert gone["ok"] is False and "two confirmations" in gone["error"]
    assert gmail.disconnect(s, db, confirm=True,
                            confirm_again=True)["ok"] is True
    assert gmail.status(s, db)["connected"] is False


def test_gmail_connect_needs_oauth_client(tmp_path):
    s = _settings(tmp_path)
    started = gmail.start_connect(s)
    assert started["ok"] is False
    assert started["error"] == "gmail_not_configured"
    assert started["setup_steps"], "must say how to set it up"
    s2 = _settings(tmp_path, google_client_id="cid.apps.googleusercontent.com",
                   google_client_secret="shh")
    started = gmail.start_connect(s2)
    assert started["ok"] is True, started
    assert started["auth_url"].startswith(
        "https://accounts.google.com/o/oauth2/v2/auth?")
    assert "code_challenge=" in started["auth_url"]
    # An unknown state is refused — no token exchange without it.
    db = _db(tmp_path)
    assert gmail.finish_connect(
        s2, db, code="x", state="nope")["ok"] is False


# --- Database v12 ------------------------------------------------------------

def test_migration_v12_tables_exist_and_idempotent(tmp_path):
    db = _db(tmp_path)
    tables = {r[0] for r in db.query(
        "SELECT name FROM sqlite_master WHERE type='table'")}
    assert "connector_tokens" in tables
    assert "local_webhooks" in tables
    assert db.query_one(
        "SELECT version FROM schema_migrations WHERE version = 12")
    # Opening the same database again is safe.
    db2 = Database(tmp_path / "data" / "ora.sqlite3")
    assert db2.query_one(
        "SELECT version FROM schema_migrations WHERE version = 12")


# --- Local API: webhooks -----------------------------------------------------

def test_local_webhook_loopback_only_and_double_confirm(tmp_path):
    db = _db(tmp_path)
    bad = local_api.register_webhook(db, "https://example.com/hook")
    assert bad["ok"] is False and "loopback" in bad["error"]
    bad2 = local_api.register_webhook(db, "http://192.168.1.5:9999/hook")
    assert bad2["ok"] is False
    good = local_api.register_webhook(db, "http://127.0.0.1:9999/hook")
    assert good["ok"] is True, good
    wid = good["webhook"]["id"]
    once = local_api.delete_webhook(db, wid, confirm=True)
    assert once["ok"] is False
    assert local_api.list_webhooks(db), "one confirm must not delete"
    assert local_api.delete_webhook(
        db, wid, confirm=True, confirm_again=True)["ok"] is True
    assert local_api.list_webhooks(db) == []


def test_local_webhook_delivery(tmp_path):
    received = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            received.append(json.loads(self.rfile.read(length) or b"{}"))
            self.send_response(200)
            self.end_headers()

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        db = _db(tmp_path)
        local_api.register_webhook(
            db, f"http://127.0.0.1:{port}/hook")
        results = local_api.notify_webhooks(
            db, "chat_done", {"reply": "hello"})
        assert results[0]["status"] == "ok", results
        assert received[0]["event"] == "chat_done"
        assert received[0]["payload"]["reply"] == "hello"
    finally:
        server.shutdown()
        server.server_close()


# --- API routes (TestClient) -------------------------------------------------

def _client(tmp_path):
    from fastapi.testclient import TestClient
    from ora_dot import skills
    from ora_dot.main import create_app

    app = create_app()
    app.state.db = Database(tmp_path / "test.sqlite3")
    app.state.settings = Settings(
        data_dir=tmp_path, workdir=tmp_path,
        public_url="https://phone.tunnel.example")
    app.state.skills = skills.load_skills()

    class PlainAdapter:
        model = "qwen3:8b"

        def chat(self, messages, tools=None, model=None):
            return {"role": "assistant", "content": "ok"}

    app.state.adapter = PlainAdapter()
    return TestClient(app)


def test_api_connectors_list_and_gmail_status(tmp_path):
    client = _client(tmp_path)
    r = client.get("/api/connectors")
    assert r.status_code == 200, r.text
    names = {c["name"]: c["status"] for c in r.json()["connectors"]}
    assert names["gmail"] == "not_configured"
    # Phase 4: Google Calendar is a live connector now (8.2), no
    # longer a planned stub; Outlook stays planned (8.3).
    assert names["google-calendar"] == "not_configured"
    assert names["outlook-imap"] == "planned"
    r = client.get("/api/connectors/gmail/status")
    assert r.status_code == 200
    assert r.json()["connected"] is False
    assert r.json()["setup_steps"], "must tell the user how to set up"


def test_api_gmail_send_needs_approval_then_sends(tmp_path):
    transport = FakeGmailTransport()
    gmail.set_fake_transport(transport)
    try:
        client = _client(tmp_path)
        r = client.post("/api/connectors/gmail/send", json={
            "to": "alex@example.com", "subject": "Hi", "body": "hello"})
        assert r.status_code == 200, r.text
        data = r.json()
        assert data.get("needs_approval") is True, data
        assert transport.sent == []
        approval_id = data["approval_id"]
        r = client.post(f"/api/approvals/{approval_id}/approve", json={})
        assert r.status_code == 200, r.text
        assert r.json()["result"]["ok"] is True, r.text
        assert len(transport.sent) == 1
    finally:
        gmail.clear_fake_transport()


def test_api_mcp_server_live_tools_and_call(tmp_path):
    script = _fake_server_script(tmp_path)
    client = _client(tmp_path)
    r = client.post("/api/mcp/servers", json={
        "name": "fake", "transport": "stdio",
        "command": [sys.executable, str(script)], "approved": True})
    assert r.status_code == 200, r.text
    assert r.json()["ok"] is True, r.text
    r = client.get("/api/mcp/servers/fake/tools")
    assert r.status_code == 200, r.text
    assert r.json()["ok"] is True, r.text
    assert [t["name"] for t in r.json()["tools"]] == ["echo", "search"]
    r = client.post("/api/mcp/servers/fake/tools/echo/call",
                    json={"arguments": {"text": "ping"}})
    assert r.status_code == 200, r.text
    assert r.json()["ok"] is True and r.json()["text"] == "echo:ping", r.text
    r = client.request("DELETE", "/api/mcp/servers/fake",
                       json={"confirm": True, "confirm_again": True})
    assert r.status_code == 200, r.text
    assert r.json()["ok"] is True


def test_api_local_status_and_chat(tmp_path):
    client = _client(tmp_path)
    r = client.get("/api/local/status")
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["app"] == "ora-dot"
    assert "chat" in data["endpoints"]
    assert any(c["name"] == "gmail" for c in data["connectors"])
    r = client.post("/api/local/chat", json={"message": "hello"})
    assert r.status_code == 202, r.text
    run_id = r.json()["run_id"]
    for _ in range(50):
        time.sleep(0.2)
        got = client.get(f"/api/chat/runs/{run_id}")
        if got.json()["status"] in ("done", "error", "cancelled"):
            break
    assert got.json()["status"] == "done", got.text
    assert got.json()["result"]["reply"] == "ok"


def test_api_local_webhook_rejects_remote_url(tmp_path):
    client = _client(tmp_path)
    r = client.post("/api/local/webhooks",
                    json={"url": "https://example.com/hook"})
    assert r.status_code == 200
    assert r.json()["ok"] is False
