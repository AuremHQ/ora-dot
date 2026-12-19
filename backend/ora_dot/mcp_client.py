"""MCP client (Dot v2, lane G — item 14.1).

A real MCP (Model Context Protocol) client so MCP servers plug into
Dot as tools. Two transports, both speaking JSON-RPC 2.0:

- **stdio** — the common case: a local MCP server is a subprocess
  (``command`` + argv, no shell). Newline-delimited JSON-RPC on its
  stdin/stdout. This is how most MCP servers ship (``npx``, ``uvx``,
  a local binary).
- **Streamable HTTP** — a server at an http(s) URL. Plain JSON
  responses, plus ``text/event-stream`` (SSE) responses parsed for
  ``data:`` lines.

What this module does NOT do: it never invents a server, never
downloads one, and never runs a command through a shell — the stdio
transport takes an argv list and execs it directly (see
mcp_servers.py for the allow-listing/validation on add). A server
that exits, hangs, or answers garbage fails the call with a plain
error dict — the chat turn survives, the failure is audited like any
other tool failure.

Protocol version negotiated: ``2024-11-05``.
"""

import contextlib
import json
import queue
import subprocess
import threading

import httpx

PROTOCOL_VERSION = "2024-11-05"
CLIENT_NAME = "ora-dot"
CLIENT_VERSION = "0.1.0"

DEFAULT_TIMEOUT = 30.0
DEFAULT_CALL_TIMEOUT = 120.0


class MCPError(Exception):
    """A failed MCP call — server error, bad reply, timeout, or exit."""


def _content_to_text(content) -> str:
    """Flatten MCP result content blocks to plain text.

    Text blocks contribute their text; anything else is JSON so the
    model still sees it instead of silently dropping it.
    """
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    parts = []
    for block in content if isinstance(content, list) else [content]:
        if isinstance(block, dict) and block.get("type") == "text":
            parts.append(str(block.get("text", "")))
        else:
            parts.append(json.dumps(block, default=str))
    return "\n".join(p for p in parts if p)


def _tools_from_result(result: dict) -> list[dict]:
    tools = []
    for t in result.get("tools") or []:
        if not isinstance(t, dict) or not t.get("name"):
            continue
        tools.append({
            "name": str(t["name"]),
            "description": str(t.get("description") or ""),
            "inputSchema": t.get("inputSchema") or {"type": "object"},
        })
    return tools


class _BaseClient:
    """Shared initialize/list/call shape; transports implement _send."""

    def _send(self, method: str, params: dict | None,
              timeout: float) -> dict:
        raise NotImplementedError

    def initialize(self, timeout: float = DEFAULT_TIMEOUT) -> dict:
        result = self._send("initialize", {
            "protocolVersion": PROTOCOL_VERSION,
            "capabilities": {},
            "clientInfo": {"name": CLIENT_NAME, "version": CLIENT_VERSION},
        }, timeout)
        # Best effort only: the notification goes out if the
        # server's stdin is still open.
        with contextlib.suppress(OSError, ValueError):
            self._notify("notifications/initialized")
        return result

    def _notify(self, method: str) -> None:
        raise NotImplementedError

    def ping(self, timeout: float = DEFAULT_TIMEOUT) -> dict:
        return self._send("ping", None, timeout)

    def list_tools(self, timeout: float = DEFAULT_TIMEOUT) -> list[dict]:
        result = self._send("tools/list", None, timeout)
        return _tools_from_result(result)

    def call_tool(self, name: str, args: dict | None,
                  timeout: float = DEFAULT_CALL_TIMEOUT) -> dict:
        """Call one MCP tool. Returns {"ok", "text", "is_error"}.

        Never raises for a server-side tool error — that comes back
        as ok=False with the server's text, so the model can say what
        happened instead of the turn crashing.
        """
        try:
            result = self._send("tools/call", {
                "name": name,
                "arguments": args or {},
            }, timeout)
        except MCPError as e:
            return {"ok": False, "text": str(e), "is_error": True}
        text = _content_to_text(result.get("content"))
        if result.get("isError"):
            return {"ok": False, "text": text or "MCP tool reported an error",
                    "is_error": True}
        return {"ok": True, "text": text, "is_error": False}

    def close(self) -> None:
        pass


class StdioMCPClient(_BaseClient):
    """An MCP server as a local subprocess (argv, no shell)."""

    def __init__(self, command: list[str], env: dict | None = None,
                 cwd: str | None = None):
        if not command:
            raise MCPError("stdio MCP server needs a command")
        try:
            self._proc = subprocess.Popen(
                command,
                stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, text=True, bufsize=1,
                env=env, cwd=cwd,
                # No visible console: an MCP server is a long-lived
                # background process, not something the user asked
                # to see.
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except Exception as e:
            raise MCPError(f"could not start MCP server {command[0]}: {e}") from e
        self._next_id = 1
        self._pending: dict[int, queue.Queue] = {}
        self._lock = threading.Lock()
        self._closed = False
        self._reader = threading.Thread(target=self._read_loop, daemon=True)
        self._reader.start()

    def _read_loop(self) -> None:
        try:
            # stdout closed on exit.
            with contextlib.suppress(OSError, ValueError, AttributeError):
                for line in self._proc.stdout or ():
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        msg = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    msg_id = msg.get("id")
                    if isinstance(msg_id, int) and msg_id in self._pending:
                        self._pending[msg_id].put(msg)
                    # Notifications / responses to unknown ids are ignored.
        finally:
            # Server exited: unblock every waiter with an error.
            for q in list(self._pending.values()):
                q.put({"error": {"message": "MCP server exited"}})

    def _send(self, method: str, params: dict | None,
              timeout: float) -> dict:
        if self._proc.poll() is not None:
            raise MCPError("MCP server has exited")
        with self._lock:
            msg_id = self._next_id
            self._next_id += 1
        reply_q: queue.Queue = queue.Queue()
        self._pending[msg_id] = reply_q
        payload = {"jsonrpc": "2.0", "id": msg_id, "method": method}
        if params is not None:
            payload["params"] = params
        try:
            stdin = self._proc.stdin
            if stdin is None:
                raise BrokenPipeError("MCP server stdin is closed")
            stdin.write(json.dumps(payload) + "\n")
            stdin.flush()
        except Exception as e:
            self._pending.pop(msg_id, None)
            raise MCPError(f"could not write to MCP server: {e}") from e
        try:
            msg = reply_q.get(timeout=timeout)
        except queue.Empty as e:
            self._pending.pop(msg_id, None)
            raise MCPError(f"MCP request '{method}' timed out after {timeout}s") from e
        finally:
            self._pending.pop(msg_id, None)
        if "error" in msg:
            err = msg["error"]
            detail = err.get("message", "unknown error") if isinstance(err, dict) else str(err)
            raise MCPError(f"MCP server error on '{method}': {detail}")
        if "result" not in msg:
            raise MCPError(f"MCP server gave no result for '{method}'")
        return msg["result"]

    def _notify(self, method: str) -> None:
        # Best effort only: a dead server's stdin is gone.
        with contextlib.suppress(OSError, ValueError):
            stdin = self._proc.stdin
            if stdin is None:
                return
            stdin.write(
                json.dumps({"jsonrpc": "2.0", "method": method}) + "\n")
            stdin.flush()

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self._proc.terminate()
            self._proc.wait(timeout=5)
        except (OSError, subprocess.TimeoutExpired):
            # Already gone, or stubborn — fall back to kill.
            with contextlib.suppress(OSError):
                self._proc.kill()


class HttpMCPClient(_BaseClient):
    """An MCP server over Streamable HTTP (JSON or SSE replies)."""

    def __init__(self, url: str, headers: dict | None = None,
                 client: httpx.Client | None = None):
        self._url = url
        self._headers = dict(headers or {})
        self._client = client or httpx.Client(timeout=DEFAULT_CALL_TIMEOUT)
        self._owns_client = client is None
        self._next_id = 1
        self._session_id: str | None = None

    def _parse_response(self, response: httpx.Response) -> dict:
        content_type = response.headers.get("content-type", "")
        if "text/event-stream" in content_type:
            for line in response.text.splitlines():
                line = line.strip()
                if line.startswith("data:"):
                    try:
                        return json.loads(line[5:].strip())
                    except json.JSONDecodeError:
                        continue
            raise MCPError("MCP server sent an empty SSE stream")
        try:
            return response.json()
        except ValueError as e:
            raise MCPError(f"MCP server sent non-JSON: {response.text[:200]}") from e

    def _send(self, method: str, params: dict | None,
              timeout: float) -> dict:
        msg_id = self._next_id
        self._next_id += 1
        payload = {"jsonrpc": "2.0", "id": msg_id, "method": method}
        if params is not None:
            payload["params"] = params
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            **self._headers,
        }
        if self._session_id:
            headers["Mcp-Session-Id"] = self._session_id
        try:
            response = self._client.post(
                self._url, json=payload, headers=headers, timeout=timeout)
        except httpx.HTTPError as e:
            raise MCPError(f"could not reach MCP server at {self._url}: {e}") from e
        if response.headers.get("mcp-session-id"):
            self._session_id = response.headers["mcp-session-id"]
        if response.status_code >= 400:
            raise MCPError(
                f"MCP server HTTP {response.status_code}: {response.text[:200]}")
        msg = self._parse_response(response)
        if "error" in msg:
            err = msg["error"]
            detail = err.get("message", "unknown error") if isinstance(err, dict) else str(err)
            raise MCPError(f"MCP server error on '{method}': {detail}")
        if "result" not in msg:
            raise MCPError(f"MCP server gave no result for '{method}'")
        return msg["result"]

    def _notify(self, method: str) -> None:
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            **self._headers,
        }
        if self._session_id:
            headers["Mcp-Session-Id"] = self._session_id
        try:
            self._client.post(
                self._url,
                json={"jsonrpc": "2.0", "method": method},
                headers=headers, timeout=DEFAULT_TIMEOUT)
        except httpx.HTTPError:
            pass

    def close(self) -> None:
        if self._owns_client:
            # Close is best effort.
            with contextlib.suppress(httpx.HTTPError, OSError):
                self._client.close()
