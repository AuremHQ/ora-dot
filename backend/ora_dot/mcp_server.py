"""Dot MCP server (Phase 3) — Dot as a tool for other AI apps.

A stdio MCP server over Dot's existing local HTTP API, so Claude
Desktop / Cursor / any MCP client can hand work to Dot. It is a thin
client, not a second Dot: Dot must be running, and every call goes
through the local API on loopback — one run registry, one GPU slot,
one approval gate, and every reply lands in Dot's chat thread by the
normal chat path.

Bound list (MausBot's bound list, copied as the safety shape):
inspect bots/conversations, read/search transcripts, create
bots/conversations/schedule-tasks, send work, wait, switch model,
interrupt. NEVER exposed: approval grants, deletion, credentials,
computer lifecycle. The tool list is a constant; widening it needs
Teji's explicit GO per tool.

Protocol: JSON-RPC 2.0, one object per line on stdin/stdout, protocol
version 2024-11-05 — the same version Dot's own MCP client speaks
(mcp_client.PROTOCOL_VERSION). No new dependency: stdlib + httpx.

Auth: the per-install desktop token, read (never created) from
<data_dir>/desktop-token and sent as x-ora-dot-token. The token is
never logged, never returned to the MCP client, never written to
config. Run as: python -m ora_dot.mcp_server  (from backend/).
"""

import argparse
import json
import os
import sys
import time
from pathlib import Path

import httpx

from .mcp_client import PROTOCOL_VERSION

SERVER_NAME = "ora-dot"
SERVER_VERSION = "0.1.0"
DEFAULT_URL = "http://127.0.0.1:8898"
DESKTOP_TOKEN_FILE = "desktop-token"
# A wait never blocks the client past this, whatever it asks for.
MAX_WAIT_SECONDS = 600.0
# The reply text a wait returns is capped — the full reply is already
# in Dot's chat thread, which is the record.
MAX_REPLY_CHARS = 8000

SCHEDULE_KINDS = ("daily", "weekly", "cron", "interval", "once")
CONVERSATION_STATES = ("active", "pinned", "archived", "trash", "all")


class DotAPIError(Exception):
    """A call to Dot's local API failed — Dot down, bad token, or
    the API refused the request (its error text is carried)."""


class ToolError(Exception):
    """A tool call was refused or failed — reported to the MCP
    client as an isError result, never a protocol error."""


def _str_prop(description, default=None):
    prop = {"type": "string", "description": description}
    if default is not None:
        prop["default"] = default
    return prop


TOOLS = [
    {
        "name": "list_bots",
        "description": "List Dot's bots (the roster: Dot plus any "
                       "named bots, each with its own persona, skills "
                       "and thread).",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "list_conversations",
        "description": "List Dot's conversations — a bot's threads "
                       "are its channels. Newest activity first.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "bot_id": _str_prop("Only this bot's threads."),
                "state": {
                    "type": "string",
                    "description": "Which threads: active, pinned, "
                                   "archived, trash, or all.",
                    "enum": list(CONVERSATION_STATES),
                    "default": "active",
                },
            },
        },
    },
    {
        "name": "read_transcript",
        "description": "Read one conversation (one channel thread): "
                       "its title, bot, and messages.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "conversation_id": _str_prop(
                    "The conversation id from list_conversations."),
                "limit": {
                    "type": "integer",
                    "description": "How many of the most recent "
                                   "messages to return.",
                    "default": 100, "minimum": 1, "maximum": 500,
                },
            },
            "required": ["conversation_id"],
        },
    },
    {
        "name": "search_transcripts",
        "description": "Full-text search over all chat history. "
                       "Each match carries a short snippet around the "
                       "hit, never whole messages.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": _str_prop("Words to search for."),
                "limit": {
                    "type": "integer",
                    "description": "How many matches to return.",
                    "default": 20, "minimum": 1, "maximum": 100,
                },
            },
            "required": ["query"],
        },
    },
    {
        "name": "create_bot",
        "description": "Create a named bot in the roster: a persona "
                       "with a job, instructions, an optional local "
                       "model, and an optional skill subset (empty "
                       "means all skills).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "name": _str_prop("The bot's name (1-40 chars)."),
                "job": _str_prop("What the bot does, in one line.",
                                 ""),
                "instructions": _str_prop(
                    "How the bot should behave (max 2000 chars).", ""),
                "model": _str_prop(
                    "A local Ollama model tag for this bot; empty "
                    "means Dot's default (qwen3:8b).", ""),
                "skills": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Skill names this bot may use; "
                                   "empty or omitted means all.",
                },
            },
            "required": ["name"],
        },
    },
    {
        "name": "create_conversation",
        "description": "Start a new conversation (a new channel "
                       "thread) for a bot. Sending work to a bot "
                       "without a conversation id starts one too.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "title": _str_prop("Title for the new thread.", ""),
                "bot_id": _str_prop("Which bot owns the thread.",
                                    "main"),
            },
        },
    },
    {
        "name": "create_task",
        "description": "Create a SCHEDULED task for a bot: Dot runs "
                       "the instruction on the schedule and the "
                       "result lands in the bot's chat. Schedule "
                       "tasks only — event triggers (email, webhook) "
                       "cannot be created from here.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "name": _str_prop("The task's name."),
                "instruction": _str_prop("What Dot should do when "
                                         "the task fires."),
                "schedule_kind": {
                    "type": "string",
                    "description": "daily, weekly, cron, interval, "
                                   "or once.",
                    "enum": list(SCHEDULE_KINDS),
                },
                "schedule_value": _str_prop(
                    "The schedule: a time (daily 09:00), a weekday "
                    "and time (weekly Mon 09:00), a cron expression, "
                    "an interval (every 30 minutes), or a date-time "
                    "(once)."),
                "bot_id": _str_prop("Which bot runs the task.",
                                    "main"),
            },
            "required": ["name", "instruction", "schedule_kind",
                         "schedule_value"],
        },
    },
    {
        "name": "send_work",
        "description": "Hand work to a bot: start a chat run with "
                       "the message. The reply is saved in the bot's "
                       "thread in Dot's chat — follow the run with "
                       "wait_for_run to read it here too. A new "
                       "thread's id is assigned when the run starts, "
                       "so it arrives with the wait, not the send.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "message": _str_prop("The work, as a chat message."),
                "bot_id": _str_prop("Which bot does the work."),
                "conversation_id": _str_prop(
                    "An existing thread to continue; omitted starts "
                    "a new thread for the bot."),
            },
            "required": ["message"],
        },
    },
    {
        "name": "wait_for_run",
        "description": "Wait for a run started by send_work. Returns "
                       "its status and, when done, its reply. A "
                       "timeout is not an error: it returns the last "
                       "status with timed_out true, so the caller can "
                       "wait again. timeout_seconds 0 polls once.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "run_id": _str_prop("The run id from send_work."),
                "timeout_seconds": {
                    "type": "number",
                    "description": "How long to wait, in seconds.",
                    "default": 120, "minimum": 0,
                    "maximum": MAX_WAIT_SECONDS,
                },
            },
            "required": ["run_id"],
        },
    },
    {
        "name": "switch_model",
        "description": "Switch ONE bot's model to a local Ollama "
                       "model. Only that bot changes — Dot's default "
                       "model never moves. An empty model resets the "
                       "bot to the default.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "bot_id": _str_prop("The bot to switch."),
                "model": _str_prop("A local Ollama model tag, or "
                                   "empty to reset to the default."),
            },
            "required": ["bot_id", "model"],
        },
    },
    {
        "name": "interrupt_run",
        "description": "Stop one run. Idempotent: stopping a run "
                       "that already finished reports "
                       "already_completed and leaves its reply alone.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "run_id": _str_prop("The run id from send_work."),
            },
            "required": ["run_id"],
        },
    },
]


# --- Dot's local API ---------------------------------------------------------

class DotAPI:
    """Thin client over Dot's local HTTP API. One method per
    endpoint the bound tools use; every call carries the desktop
    token. A ready httpx.Client may be injected (tests)."""

    def __init__(self, base_url, token, client=None):
        self.base_url = str(base_url).rstrip("/")
        self._token = token
        self._client = client or httpx.Client(
            base_url=self.base_url, timeout=30.0)

    def _request(self, method, path, json_body=None, params=None):
        headers = {"x-ora-dot-token": self._token}
        try:
            resp = self._client.request(
                method, path, json=json_body, params=params,
                headers=headers)
        except httpx.HTTPError as e:
            raise DotAPIError(
                f"Dot is not answering at {self.base_url} "
                f"({e.__class__.__name__}: {e}) — is Dot running?"
            ) from e
        try:
            body = resp.json()
        except ValueError:
            body = {}
        if resp.status_code >= 400:
            error = ""
            if isinstance(body, dict):
                error = str(body.get("error") or "")
            raise DotAPIError(
                error or f"Dot refused {method} {path}: "
                         f"HTTP {resp.status_code}")
        return body

    def health(self):
        return self._request("GET", "/api/health")

    def list_bots(self):
        return self._request("GET", "/api/bots")

    def create_bot(self, name, job="", instructions="", model="",
                   skills=None):
        body = {"name": name, "job": job, "instructions": instructions,
                "model": model}
        if skills is not None:
            body["skills"] = skills
        return self._request("POST", "/api/bots", json_body=body)

    def update_bot_model(self, bot_id, model):
        return self._request("PATCH", f"/api/bots/{bot_id}",
                             json_body={"model": model})

    def list_conversations(self, bot_id=None, state="active"):
        params = {"state": state}
        if bot_id is not None:
            params["bot_id"] = bot_id
        return self._request("GET", "/api/conversations", params=params)

    def create_conversation(self, title=None, bot_id="main"):
        return self._request("POST", "/api/conversations",
                             json_body={"title": title or "",
                                        "bot_id": bot_id})

    def read_transcript(self, conversation_id):
        return self._request("GET",
                             f"/api/conversations/{conversation_id}")

    def search_transcripts(self, query, limit=20):
        return self._request("GET", "/api/conversations/search",
                             params={"q": query, "limit": limit})

    def create_task(self, name, instruction, schedule_kind,
                    schedule_value, bot_id="main"):
        return self._request("POST", "/api/tasks", json_body={
            "name": name, "instruction": instruction,
            "schedule_kind": schedule_kind,
            "schedule_value": schedule_value, "bot_id": bot_id})

    def send_work(self, message, bot_id=None, conversation_id=None):
        body = {"message": message}
        if bot_id is not None:
            body["bot_id"] = bot_id
        if conversation_id is not None:
            body["conversation_id"] = conversation_id
        return self._request("POST", "/api/chat", json_body=body)

    def get_run(self, run_id):
        return self._request("GET", f"/api/chat/runs/{run_id}")

    def interrupt_run(self, run_id):
        return self._request("POST", f"/api/chat/runs/{run_id}/stop",
                             json_body={})


def read_desktop_token(data_dir):
    """Read-only read of the per-install desktop token. Never
    creates one — a token minted here would be one the running
    Dot server does not know, so a missing file means Dot is not
    set up (or this is the wrong data dir)."""
    path = Path(data_dir) / DESKTOP_TOKEN_FILE
    try:
        token = path.read_text(encoding="utf-8").strip()
    except OSError as e:
        raise DotAPIError(
            "Dot is not set up yet — no desktop token at "
            f"{path} (is ORA_DOT_DATA_DIR pointing at Dot's data "
            "dir, and has Dot run once?)"
        ) from e
    if not token:
        raise DotAPIError(
            f"Dot's desktop token file is empty: {path}")
    return token


# --- tool handlers -----------------------------------------------------------

def _req_str(args, name):
    value = args.get(name)
    if not isinstance(value, str) or not value.strip():
        raise ToolError(f"{name} is required and must be a "
                        "non-empty string")
    return value.strip()


def _opt_str(args, name, default=None):
    value = args.get(name, default)
    if value is None:
        return default
    if not isinstance(value, str):
        raise ToolError(f"{name} must be a string")
    return value


def _opt_int(args, name, default, minimum, maximum):
    value = args.get(name, default)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ToolError(f"{name} must be a number")
    return max(minimum, min(maximum, int(value)))


def _run_summary(run, timed_out):
    """One shape for a run, whatever its state: status, reply when
    done, partial text while running, error when failed."""
    result = run.get("result") or {}
    reply = result.get("reply") if isinstance(result, dict) else None
    summary = {
        "run_id": run.get("run_id"),
        # A new thread's id is assigned when the run starts, so it
        # may only be known here (from the run or its result), not
        # in the send_work reply.
        "conversation_id": run.get("conversation_id") or (
            result.get("conversation_id") if isinstance(result, dict)
            else None),
        "status": run.get("status"),
        "timed_out": timed_out,
    }
    if reply:
        summary["reply"] = str(reply)[:MAX_REPLY_CHARS]
    partial = run.get("partial_reply") or ""
    if partial and run.get("status") != "done":
        summary["partial_reply"] = str(partial)[:MAX_REPLY_CHARS]
    if run.get("error"):
        summary["error"] = str(run["error"])[:500]
    return summary


def _tool_list_bots(api, args, sleep):
    return api.list_bots()


def _tool_list_conversations(api, args, sleep):
    state = _opt_str(args, "state", "active") or "active"
    if state not in CONVERSATION_STATES:
        raise ToolError(
            f"state must be one of {', '.join(CONVERSATION_STATES)}")
    return api.list_conversations(bot_id=_opt_str(args, "bot_id"),
                                  state=state)


def _tool_read_transcript(api, args, sleep):
    conversation_id = _req_str(args, "conversation_id")
    limit = _opt_int(args, "limit", 100, 1, 500)
    convo = api.read_transcript(conversation_id)
    messages = convo.get("messages") or []
    kept = messages[-limit:]
    return {
        "id": convo.get("id", conversation_id),
        "title": convo.get("title", ""),
        "bot_id": convo.get("bot_id", ""),
        "message_count": convo.get("message_count", len(messages)),
        "messages": [{"role": m.get("role", ""),
                      "content": m.get("content", "")} for m in kept],
    }


def _tool_search_transcripts(api, args, sleep):
    query = _req_str(args, "query")
    limit = _opt_int(args, "limit", 20, 1, 100)
    return api.search_transcripts(query, limit=limit)


def _tool_create_bot(api, args, sleep):
    name = _req_str(args, "name")
    skills = args.get("skills")
    if skills is not None and (
            not isinstance(skills, list)
            or not all(isinstance(s, str) for s in skills)):
        raise ToolError("skills must be a list of skill names")
    return api.create_bot(
        name,
        job=_opt_str(args, "job", "") or "",
        instructions=_opt_str(args, "instructions", "") or "",
        model=_opt_str(args, "model", "") or "",
        skills=skills)


def _tool_create_conversation(api, args, sleep):
    return api.create_conversation(
        title=_opt_str(args, "title"),
        bot_id=_opt_str(args, "bot_id", "main") or "main")


def _tool_create_task(api, args, sleep):
    # Schedule tasks only. A trigger_kind of gmail/webhook is
    # refused here, before anything reaches Dot: a webhook trigger
    # would hand its once-only secret to an external client.
    trigger_kind = args.get("trigger_kind")
    if trigger_kind is not None and trigger_kind != "schedule":
        raise ToolError(
            "only schedule tasks can be created from here — "
            "email and webhook triggers stay in Dot itself")
    name = _req_str(args, "name")
    instruction = _req_str(args, "instruction")
    schedule_kind = _req_str(args, "schedule_kind")
    if schedule_kind not in SCHEDULE_KINDS:
        raise ToolError(
            "schedule_kind must be one of "
            f"{', '.join(SCHEDULE_KINDS)}")
    schedule_value = _req_str(args, "schedule_value")
    return api.create_task(
        name, instruction, schedule_kind, schedule_value,
        bot_id=_opt_str(args, "bot_id", "main") or "main")


def _tool_send_work(api, args, sleep):
    message = _req_str(args, "message")
    run = api.send_work(message,
                        bot_id=_opt_str(args, "bot_id"),
                        conversation_id=_opt_str(args,
                                                 "conversation_id"))
    return {
        "run_id": run.get("run_id"),
        "conversation_id": run.get("conversation_id"),
        "bot_id": run.get("bot_id"),
        "status": run.get("status"),
    }


def _tool_wait_for_run(api, args, sleep):
    run_id = _req_str(args, "run_id")
    timeout = args.get("timeout_seconds", 120)
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)):
        raise ToolError("timeout_seconds must be a number")
    timeout = max(0.0, min(float(timeout), MAX_WAIT_SECONDS))
    deadline = time.monotonic() + timeout
    last = None
    while True:
        last = api.get_run(run_id)
        status = last.get("status")
        if status in ("done", "cancelled", "error"):
            return _run_summary(last, timed_out=False)
        if time.monotonic() >= deadline:
            return _run_summary(last, timed_out=True)
        sleep(0.5)


def _tool_switch_model(api, args, sleep):
    bot_id = _req_str(args, "bot_id")
    if "model" not in args or not isinstance(args.get("model"), str):
        raise ToolError("model is required and must be a string "
                        "(empty resets the bot to Dot's default)")
    return api.update_bot_model(bot_id, args["model"])


def _tool_interrupt_run(api, args, sleep):
    run_id = _req_str(args, "run_id")
    result = api.interrupt_run(run_id)
    # The API nests the run: {"reason", "run": {...public...}}.
    run = result.get("run") or {}
    return {
        "run_id": result.get("run_id", run_id),
        "status": run.get("status") or result.get("status"),
        "reason": result.get("reason", ""),
        "stopped": bool(result.get("stopped", False)),
    }


_TOOL_HANDLERS = {
    "list_bots": _tool_list_bots,
    "list_conversations": _tool_list_conversations,
    "read_transcript": _tool_read_transcript,
    "search_transcripts": _tool_search_transcripts,
    "create_bot": _tool_create_bot,
    "create_conversation": _tool_create_conversation,
    "create_task": _tool_create_task,
    "send_work": _tool_send_work,
    "wait_for_run": _tool_wait_for_run,
    "switch_model": _tool_switch_model,
    "interrupt_run": _tool_interrupt_run,
}


# --- JSON-RPC dispatcher -----------------------------------------------------

def _result(req_id, result):
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def _error(req_id, code, message):
    return {"jsonrpc": "2.0", "id": req_id,
            "error": {"code": code, "message": message}}


def handle_request(api, msg, sleep=time.sleep):
    """One JSON-RPC message in, one response dict out (or None for a
    notification). Pure apart from the api calls — no stdio here,
    so tests drive it directly."""
    if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0" \
            or "method" not in msg:
        req_id = msg.get("id") if isinstance(msg, dict) else None
        return _error(req_id, -32600, "invalid Request object")
    method = msg["method"]
    req_id = msg.get("id")
    if req_id is None:
        # A notification (e.g. notifications/initialized): no reply.
        return None
    if method == "initialize":
        return _result(req_id, {
            "protocolVersion": PROTOCOL_VERSION,
            "capabilities": {"tools": {}},
            "serverInfo": {"name": SERVER_NAME,
                           "version": SERVER_VERSION},
        })
    if method == "ping":
        return _result(req_id, {})
    if method == "tools/list":
        return _result(req_id, {"tools": TOOLS})
    if method != "tools/call":
        return _error(req_id, -32601, f"method not found: {method}")
    params = msg.get("params") or {}
    name = params.get("name")
    handler = _TOOL_HANDLERS.get(name) if isinstance(name, str) else None
    if handler is None:
        return _error(req_id, -32602, f"unknown tool: {name}")
    args = params.get("arguments") or {}
    if not isinstance(args, dict):
        return _error(req_id, -32602, "arguments must be an object")
    try:
        result = handler(api, args, sleep)
    except (ToolError, DotAPIError) as e:
        return _result(req_id, {
            "content": [{"type": "text", "text": str(e)}],
            "isError": True,
        })
    except Exception as e:  # noqa: BLE001 — a tool must never kill
        # the server; the client gets a plain error instead.
        return _result(req_id, {
            "content": [{"type": "text",
                         "text": f"tool {name} failed: {e}"}],
            "isError": True,
        })
    return _result(req_id, {
        "content": [{"type": "text",
                     "text": json.dumps(result, default=str)}],
    })


def serve_stdio(api, in_stream=None, out_stream=None):
    """The stdio loop: one JSON object per line in, one per line
    out. Logs never go to stdout — stdout IS the protocol. EOF
    ends the loop cleanly."""
    in_stream = sys.stdin if in_stream is None else in_stream
    out_stream = sys.stdout if out_stream is None else out_stream
    for line in in_stream:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            out_stream.write(json.dumps(
                _error(None, -32700, "parse error")) + "\n")
            out_stream.flush()
            continue
        resp = handle_request(api, msg)
        if resp is None:
            continue
        out_stream.write(json.dumps(resp) + "\n")
        out_stream.flush()


# --- entry point ---------------------------------------------------------------

def main(argv=None):
    """Build the api client, check Dot is up, serve stdio. Returns
    an exit code; errors go to stderr, never stdout."""
    parser = argparse.ArgumentParser(
        prog="ora_dot.mcp_server",
        description="Dot MCP server — Dot as a tool for MCP clients.")
    parser.add_argument("--url", default=os.environ.get(
        "ORA_DOT_URL", DEFAULT_URL),
        help="Dot's local API base URL "
             f"(default {DEFAULT_URL}; env ORA_DOT_URL)")
    parser.add_argument("--data-dir", default=None,
                        help="Dot's data dir, holding desktop-token "
                             "(default: Dot's own data dir; env "
                             "ORA_DOT_DATA_DIR)")
    args = parser.parse_args(argv)
    data_dir = args.data_dir or os.environ.get("ORA_DOT_DATA_DIR")
    if data_dir is None:
        from .config import Settings

        data_dir = Settings.from_env().data_dir
    try:
        token = read_desktop_token(data_dir)
        api = DotAPI(args.url, token)
        api.health()
    except DotAPIError as e:
        print(f"ora-dot MCP server: {e}", file=sys.stderr)
        print("Start Dot first, then start this server again.",
              file=sys.stderr)
        return 1
    serve_stdio(api)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
