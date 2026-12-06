"""MCP server registry (Dot v2, lane G — item 14.1).

Where Dot's MCP servers live: ``<data_dir>/mcp-servers.json`` — the
same shape as the plugin registry (``plugins.json``): one entry per
server, plus enabled/disabled. A server entry holds NO secret: for a
stdio server it holds the command argv and the NAMES of the env vars
to pass through (values come from the process environment at launch);
for an HTTP server it holds the URL.

Adding a server needs the user's explicit approval (``approved=True``,
shown on the add card first) — a server is local code that runs on
the PC, so it is installed like a skill, not silently. Removing one
is a delete under Permission Model v2 rule 4: two confirmations.

Tools: every tool of every ENABLED server becomes a Dot tool named
``mcp__<server>__<tool>`` (sanitised to [a-zA-Z0-9_-]). The agent
loop appends these schemas to the skill's tools (see agent.py), and
tools.run_tool dispatches the ``mcp__`` prefix here.

Mutating or not: MCP tools are opaque — Dot cannot know from the
schema whether a tool writes anything. So a tool is MUTATING unless
the server entry lists it in ``read_only_tools`` (the user marks the
tools they know only read, e.g. a search tool). Unknown = gated: a
chat/extension call opens an approval card first, exactly like
write_file. A direct API call (the user doing it themselves) runs
without a card.
"""

import contextlib
import json
import os
import re
import time
from pathlib import Path

import httpx

from . import mcp_client
from .config import Settings

_REGISTRY_FILE = "mcp-servers.json"
_TOOL_CACHE_TTL_SECONDS = 60.0

_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
_TOOL_NAME_RE = re.compile(r"[^A-Za-z0-9_-]+")
# A stdio command must be one executable, not a shell line: no
# metacharacters, no spaces inside the executable itself.
_BAD_COMMAND_CHARS = set(";|&$`<>\\\"\n\r\t ")

_tool_cache: dict = {"at": 0.0, "registry_mtime": 0.0, "schemas": []}
_client_factory = None  # test hook: factory(server_entry) -> client


def set_client_factory(factory) -> None:
    """Test hook — replace the real client constructor (fake servers)."""
    global _client_factory
    _client_factory = factory


def clear_client_factory() -> None:
    global _client_factory
    _client_factory = None


def _registry_path(settings: Settings) -> Path:
    return Path(settings.data_dir) / _REGISTRY_FILE


def _load_registry(settings: Settings) -> dict:
    path = _registry_path(settings)
    if not path.is_file():
        return {"servers": {}}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 — a corrupt registry starts empty
        return {"servers": {}}
    if not isinstance(data, dict):
        return {"servers": {}}
    data.setdefault("servers", {})
    return data


def _save_registry(settings: Settings, data: dict) -> None:
    path = _registry_path(settings)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")


def _registry_mtime(settings: Settings) -> float:
    try:
        return _registry_path(settings).stat().st_mtime
    except OSError:
        return 0.0


def _sanitise_tool_name(name: str) -> str:
    return _TOOL_NAME_RE.sub("-", str(name)).strip("-") or "tool"


def dot_tool_name(server: str, tool: str) -> str:
    return f"mcp__{server}__{_sanitise_tool_name(tool)}"


def parse_dot_tool_name(name: str) -> tuple[str, str] | None:
    """Split ``mcp__<server>__<tool>`` back into (server, tool)."""
    if not name.startswith("mcp__"):
        return None
    rest = name[len("mcp__"):]
    server, sep, tool = rest.partition("__")
    if not sep or not server or not tool:
        return None
    return server, tool


def _validate_server_entry(entry: dict) -> str | None:
    """Return an error string, or None when the entry is acceptable."""
    name = entry.get("name", "")
    if not _NAME_RE.match(str(name)):
        return ("server name must be lowercase letters, digits, '-' or "
                "'_', starting with a letter or digit")
    transport = entry.get("transport")
    if transport == "stdio":
        command = entry.get("command") or []
        if not isinstance(command, list) or not command:
            return "a stdio server needs a command (argv list)"
        exe = str(command[0])
        if not exe or any(c in _BAD_COMMAND_CHARS for c in exe):
            return ("stdio command must be one executable path/name — "
                    "no shell characters, no pipes, no redirects")
        for arg in command[1:]:
            if not isinstance(arg, str):
                return "command arguments must be strings"
        env_names = entry.get("env_names") or []
        if not isinstance(env_names, list) or not all(
                isinstance(n, str) for n in env_names):
            return "env_names must be a list of environment variable names"
    elif transport == "http":
        url = str(entry.get("url") or "")
        if not (url.startswith(("https://", "http://127.0.0.1", "http://localhost", "http://[::1]"))):
            return ("an HTTP MCP server must be https, or http on "
                    "loopback (127.0.0.1 / localhost) — plain http to "
                    "another host would leak the conversation")
    else:
        return "transport must be 'stdio' or 'http'"
    read_only = entry.get("read_only_tools") or []
    if not isinstance(read_only, list) or not all(
            isinstance(t, str) for t in read_only):
        return "read_only_tools must be a list of tool names"
    return None


def list_servers(settings: Settings) -> list[dict]:
    """All configured servers, public shape only (no env values —
    none are stored, only names)."""
    registry = _load_registry(settings)
    out = []
    for entry in sorted(registry["servers"].values(),
                        key=lambda e: e.get("name", "")):
        out.append({
            "name": entry["name"],
            "transport": entry["transport"],
            "command": entry.get("command") or [],
            "url": entry.get("url") or "",
            "env_names": entry.get("env_names") or [],
            "read_only_tools": entry.get("read_only_tools") or [],
            "enabled": bool(entry.get("enabled", True)),
            "added_at": entry.get("added_at", ""),
        })
    return out


def add_server(settings: Settings, *, name: str, transport: str,
               command: list[str] | None = None,
               args: list[str] | None = None,
               env_names: list[str] | None = None,
               url: str | None = None,
               read_only_tools: list[str] | None = None,
               approved: bool = False) -> dict:
    """Add an MCP server. Needs the user's explicit approval."""
    if not approved:
        return {"ok": False,
                "error": "adding an MCP server needs the user's explicit "
                         "approval — show the server on the add card first"}
    entry = {
        "name": (name or "").strip().lower(),
        "transport": (transport or "").strip().lower(),
        "command": list(command or []) + list(args or []),
        "url": (url or "").strip(),
        "env_names": list(env_names or []),
        "read_only_tools": list(read_only_tools or []),
        "enabled": True,
        "added_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
    }
    err = _validate_server_entry(entry)
    if err:
        return {"ok": False, "error": err}
    registry = _load_registry(settings)
    if entry["name"] in registry["servers"]:
        return {"ok": False,
                "error": f"an MCP server named '{entry['name']}' already exists"}
    registry["servers"][entry["name"]] = entry
    _save_registry(settings, registry)
    return {"ok": True, "server": _public(entry)}


def _public(entry: dict) -> dict:
    return {
        "name": entry["name"],
        "transport": entry["transport"],
        "command": entry.get("command") or [],
        "url": entry.get("url") or "",
        "env_names": entry.get("env_names") or [],
        "read_only_tools": entry.get("read_only_tools") or [],
        "enabled": bool(entry.get("enabled", True)),
        "added_at": entry.get("added_at", ""),
    }


def set_server_enabled(settings: Settings, name: str,
                       enabled: bool) -> dict:
    registry = _load_registry(settings)
    entry = registry["servers"].get(name)
    if entry is None:
        return {"ok": False, "error": f"unknown MCP server: {name}"}
    entry["enabled"] = bool(enabled)
    _save_registry(settings, registry)
    return {"ok": True, "server": _public(entry)}


def remove_server(settings: Settings, name: str, *,
                  confirm: bool = False, confirm_again: bool = False) -> dict:
    """Remove a server. Deletes are v2 rule 4: two confirmations."""
    if not (confirm and confirm_again):
        return {"ok": False,
                "error": "removing an MCP server needs two confirmations — "
                         "confirm once, then confirm again ('pakka?')"}
    registry = _load_registry(settings)
    if name not in registry["servers"]:
        return {"ok": False, "error": f"unknown MCP server: {name}"}
    del registry["servers"][name]
    _save_registry(settings, registry)
    return {"ok": True, "removed": name}


def _open_client(entry: dict):
    """Build a real (or test-fake) client for one server entry."""
    if _client_factory is not None:
        return _client_factory(entry)
    if entry["transport"] == "stdio":
        env = None
        names = entry.get("env_names") or []
        if names:
            env = dict(os.environ)
            # Only the named vars pass through; values are never stored.
            env = {k: os.environ[k] for k in names if k in os.environ}
            # Keep the rest of the environment out of the child.
            base = {"PATH": os.environ.get("PATH", ""), "HOME": os.environ.get("HOME", "")}
            base.update(env)
            env = base
        return mcp_client.StdioMCPClient(list(entry["command"]), env=env)
    return mcp_client.HttpMCPClient(str(entry["url"]))


def is_mutating_tool(settings: Settings, dot_name: str) -> bool:
    """True unless the server entry lists this tool as read-only."""
    parsed = parse_dot_tool_name(dot_name)
    if parsed is None:
        return True
    server, tool = parsed
    registry = _load_registry(settings)
    entry = registry["servers"].get(server)
    if entry is None:
        return True
    return tool not in (entry.get("read_only_tools") or [])


def list_server_tools(settings: Settings, name: str) -> dict:
    """Live tools of one server (opens it, lists, closes)."""
    registry = _load_registry(settings)
    entry = registry["servers"].get(name)
    if entry is None:
        return {"ok": False, "error": f"unknown MCP server: {name}"}
    client = None
    try:
        client = _open_client(entry)
        client.initialize()
        tools = client.list_tools()
    except mcp_client.MCPError as e:
        return {"ok": False, "error": str(e)}
    except Exception as e:  # noqa: BLE001 — a dead server is data
        return {"ok": False, "error": f"MCP server '{name}' failed: {e}"}
    finally:
        if client is not None:
            client.close()
    return {"ok": True, "server": name, "tools": [
        {"name": t["name"], "dot_name": dot_tool_name(name, t["name"]),
         "description": t["description"],
         "mutating": t["name"] not in (entry.get("read_only_tools") or [])}
        for t in tools]}


def tool_schemas(settings: Settings) -> list[dict]:
    """Ollama tool schemas for every tool of every ENABLED server.

    Cached 60 s (keyed on the registry file's mtime) — a chat turn
    must not spawn a subprocess per server per turn. A failure to
    reach a server yields no schemas for that server, never a crash.
    """
    now = time.monotonic()
    mtime = _registry_mtime(settings)
    if (now - _tool_cache["at"] < _TOOL_CACHE_TTL_SECONDS
            and _tool_cache["registry_mtime"] == mtime
            and _tool_cache["schemas"]):
        return list(_tool_cache["schemas"])
    registry = _load_registry(settings)
    schemas: list[dict] = []
    for entry in registry["servers"].values():
        if not entry.get("enabled", True):
            continue
        client = None
        try:
            # A dead server hides its tools: any failure to reach
            # it, or any malformed tool reply, yields no schemas
            # for that server, never a crash.
            with contextlib.suppress(
                    OSError, TimeoutError, ValueError, KeyError,
                    TypeError, AttributeError, httpx.HTTPError,
                    mcp_client.MCPError):
                client = _open_client(entry)
                client.initialize()
                for tool in client.list_tools():
                    schema = tool.get("inputSchema") or {"type": "object"}
                    if not isinstance(schema, dict):
                        schema = {"type": "object"}
                    schemas.append({
                        "type": "function",
                        "function": {
                            "name": dot_tool_name(entry["name"], tool["name"]),
                            "description": (
                                f"[MCP server '{entry['name']}'] "
                                f"{tool.get('description') or tool['name']}"),
                            "parameters": schema,
                        },
                    })
        finally:
            if client is not None:
                client.close()
    _tool_cache.update({"at": now, "registry_mtime": mtime,
                        "schemas": schemas})
    return list(schemas)


def call_tool(settings: Settings, dot_name: str, args: dict | None) -> dict:
    """Run one MCP tool by its Dot name. Returns {"ok", "text", ...}."""
    parsed = parse_dot_tool_name(dot_name)
    if parsed is None:
        return {"ok": False, "error": f"not an MCP tool: {dot_name}"}
    server, tool = parsed
    registry = _load_registry(settings)
    entry = registry["servers"].get(server)
    if entry is None:
        return {"ok": False, "error": f"unknown MCP server: {server}"}
    if not entry.get("enabled", True):
        return {"ok": False,
                "error": f"MCP server '{server}' is disabled"}
    client = None
    try:
        client = _open_client(entry)
        client.initialize()
        result = client.call_tool(tool, args or {})
    except mcp_client.MCPError as e:
        return {"ok": False, "error": str(e)}
    except Exception as e:  # noqa: BLE001 — a dead server is data
        return {"ok": False, "error": f"MCP server '{server}' failed: {e}"}
    finally:
        if client is not None:
            client.close()
    return {"ok": result.get("ok", False), "text": result.get("text", ""),
            "server": server, "tool": tool}
