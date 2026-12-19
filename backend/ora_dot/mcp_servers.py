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

import hashlib
import inspect
import json
import os
import re
import time
from pathlib import Path
from typing import Any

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

# M0 client rules.
RESULT_CAP = 4000          # chars of tool text the model ever sees
FAIL_FAST_S = 5.0          # start-up calls (initialize, list_tools)
MAX_FAILURES = 3           # in a row, then the server is switched off
_NPM_LAUNCHERS = ("npx", "bunx", "pnpx")
_PY_LAUNCHERS = ("uvx", "pipx")
_NPM_PIN = re.compile(
    r"^(?:@[A-Za-z0-9._~-]+/)?[A-Za-z0-9._~-]+@\d+\.\d+\.\d+"
    r"(?:[-+][0-9A-Za-z.+-]*)?$")
_PY_PIN = re.compile(
    r"^[A-Za-z0-9._-]+(?:\[[A-Za-z0-9,._-]+\])?==\d+(?:\.\d+)*"
    r"(?:[A-Za-z0-9.+-]*)?$")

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


def _launcher_name(exe: str) -> str:
    base = re.split(r"[\\/]", str(exe))[-1].lower()
    return re.sub(r"\.(?:cmd|exe|bat|ps1)$", "", base)


def check_version_pin(command: list) -> str | None:
    """A package launcher (npx, uvx, ...) must name an EXACT version.
    "latest", ranges and bare names are refused: a server that updates
    itself behind the user's back is a supply-chain hole."""
    if not command:
        return None
    exe = _launcher_name(command[0])
    if exe == "docker":
        # Docker image bhi exact tag/digest pinned ho; bare image ya
        # :latest supply-chain hole hai.
        args = [str(a) for a in command[1:]]
        image = next((a for a in reversed(args)
                      if "/" in a and not a.startswith("-")), "")
        if (not image or image.endswith(":latest")
                or (":" not in image.rsplit("/", 1)[-1]
                    and "@sha256:" not in image)):
            return ("docker MCP image must pin an exact tag or digest; "
                    "bare images and ':latest' are not allowed")
        return None
    if exe in _NPM_LAUNCHERS:
        pin_re = _NPM_PIN
        rest = [str(a) for a in command[1:]]
    elif exe in _PY_LAUNCHERS:
        pin_re = _PY_PIN
        rest = [str(a) for a in command[1:]]
        if exe == "pipx" and rest and rest[0] == "run":
            rest = rest[1:]
    else:
        return None
    pkg = next((a for a in rest if not a.startswith("-")), "")
    if not pkg or not pin_re.match(pkg):
        return (f"'{exe}' must pin an exact version of the server "
                f"(like name@1.2.3 or name==1.2.3); 'latest', ranges and "
                f"bare names are not allowed")
    return None


def tool_hash(tool: dict) -> str:
    """Fingerprint of what the model is told about a tool."""
    blob = json.dumps({
        "name": tool.get("name"), "description": tool.get("description"),
        "inputSchema": tool.get("inputSchema")},
        sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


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
        pin_err = check_version_pin(command)
        if pin_err:
            return pin_err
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
            "pinned_tools": sorted(entry.get("pinned") or {}),
            "disabled_reason": str(entry.get("disabled_reason") or ""),
        })
    return out


# Official presets (Teji Fix 6, 2026-12-16). Catalog me hona install
# nahi hai: add_preset approval + SkillSpector scan maangta hai,
# version exact pinned hai, tools mcp__<server>__<tool> namespace me
# aate hain, result RESULT_CAP se capped hai, aur native Dot tools
# (shell/browser/files/memory/vision/web_search) duplicate nahi hote.
_PRESETS: tuple[dict[str, Any], ...] = (
    {
        "id": "time",
        "name": "time",
        "title": "Time (official MCP)",
        "description": "Current time and timezone conversion.",
        "transport": "stdio",
        "command": ["uvx", "mcp-server-time==2026.12.5"],
        "env_names": [],
        "read_only_tools": ["get_current_time", "convert_time"],
        "requires_approval": True,
        "requires_scan": True,
        "native_duplicates": [],
        "source": "modelcontextprotocol/servers",
    },
    {
        "id": "github",
        "name": "github",
        "title": "GitHub (official MCP, read-only)",
        "description": "Repo files, code search, commits, issues and "
                       "pull requests through github/github-mcp-server.",
        "transport": "stdio",
        "command": [
            "docker", "run", "-i", "--rm",
            "-e", "GITHUB_PERSONAL_ACCESS_TOKEN",
            "-e", "GITHUB_READ_ONLY=1",
            "-e", "GITHUB_TOOLSETS=context,repos,issues,pull_requests",
            "ghcr.io/github/github-mcp-server:2.3.0",
        ],
        "env_names": ["GITHUB_PERSONAL_ACCESS_TOKEN"],
        "read_only_tools": [
            "get_file_contents", "search_code", "list_commits",
            "list_issues", "issue_read", "list_pull_requests",
            "pull_request_read", "search_repositories", "get_me",
        ],
        "requires_approval": True,
        "requires_scan": True,
        "native_duplicates": [],
        "source": "github/github-mcp-server",
    },
)


def list_presets() -> list[dict]:
    """Preset catalog (copy — caller asal catalog na badle)."""
    return [dict(p, command=list(p["command"]),
                 env_names=list(p["env_names"]),
                 read_only_tools=list(p["read_only_tools"]),
                 native_duplicates=list(p["native_duplicates"]))
            for p in _PRESETS]


def add_preset(settings: Settings, preset_id: str, *,
               approved: bool = False,
               scan_status: str = "") -> dict:
    """Preset add karo — approval card + SkillSpector SAFE dono bina
    kuch install/register nahi hota."""
    preset = next((p for p in _PRESETS if p["id"] == preset_id), None)
    if preset is None:
        return {"ok": False, "error": f"unknown MCP preset: {preset_id}"}
    if not approved:
        return {"ok": False,
                "error": "adding an MCP preset needs the user's explicit "
                         "approval — show the preset on the add card first"}
    if str(scan_status).strip().lower() not in {"safe", "pass", "passed"}:
        return {"ok": False,
                "error": "a SkillSpector scan marked SAFE is needed before adding a preset "
                         "— no install without a scan"}
    return add_server(
        settings, name=preset["name"], transport=preset["transport"],
        command=list(preset["command"]),
        env_names=list(preset["env_names"]),
        read_only_tools=list(preset["read_only_tools"]),
        approved=True)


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
        "pinned_tools": sorted(entry.get("pinned") or {}),
        "disabled_reason": str(entry.get("disabled_reason") or ""),
    }


def set_server_enabled(settings: Settings, name: str,
                       enabled: bool) -> dict:
    registry = _load_registry(settings)
    entry = registry["servers"].get(name)
    if entry is None:
        return {"ok": False, "error": f"unknown MCP server: {name}"}
    entry["enabled"] = bool(enabled)
    if enabled:                       # a fresh start: clear the strikes
        entry["failures"] = 0
        entry["disabled_reason"] = ""
    _save_registry(settings, registry)
    return {"ok": True, "server": _public(entry)}


def remove_server(settings: Settings, name: str, *,
                  confirm: bool = False, confirm_again: bool = False) -> dict:
    """Remove a server. Deletes are v2 rule 4: two confirmations."""
    if not (confirm and confirm_again):
        return {"ok": False,
                "error": "removing an MCP server needs two confirmations — "
                         "confirm once, then confirm again ('are you sure?')"}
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


def _fast(fn, timeout: float = FAIL_FAST_S):
    """Call a client start-up method with a short timeout when it takes
    one (the real clients do); a test fake without the argument still
    works."""
    try:
        takes = "timeout" in inspect.signature(fn).parameters
    except (TypeError, ValueError):
        takes = False
    return fn(timeout=timeout) if takes else fn()


def _record(settings: Settings, name: str, ok: bool) -> None:
    """Count a server failure (or reset on success). Three in a row
    switch the server off until the user turns it back on."""
    registry = _load_registry(settings)
    entry = registry["servers"].get(name)
    if entry is None:
        return
    if ok:
        if not entry.get("failures"):
            return
        entry["failures"] = 0
    else:
        entry["failures"] = int(entry.get("failures") or 0) + 1
        if entry["failures"] >= MAX_FAILURES and entry.get("enabled", True):
            entry["enabled"] = False
            entry["disabled_reason"] = (
                f"{MAX_FAILURES} failures in a row — switched off")
    _save_registry(settings, registry)


def pin_server_tools(settings: Settings, name: str) -> dict:
    """The user approves what the server's tools say RIGHT NOW: store a
    fingerprint of each tool. Later a changed description or schema (a
    "rug pull") hides and blocks that tool until the user pins again."""
    registry = _load_registry(settings)
    entry = registry["servers"].get(name)
    if entry is None:
        return {"ok": False, "error": f"unknown MCP server: {name}"}
    client = None
    try:
        client = _open_client(entry)
        _fast(client.initialize)
        tools = _fast(client.list_tools)
    except Exception as e:  # noqa: BLE001 — a dead server is data
        return {"ok": False, "error": f"MCP server '{name}' failed: {e}"}
    finally:
        if client is not None:
            client.close()
    entry["pinned"] = {str(t["name"]): tool_hash(t) for t in tools}
    _save_registry(settings, registry)
    _tool_cache["at"] = 0.0
    return {"ok": True, "server": name, "pinned": sorted(entry["pinned"])}


def _cap_text(text) -> tuple[str, bool]:
    t = "" if text is None else str(text)
    if len(t) <= RESULT_CAP:
        return t, False
    return (t[:RESULT_CAP]
            + f"\n...[truncated, {len(t)} chars total]"), True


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
    A pinned server only offers tools whose fingerprint still matches.
    """
    if not getattr(settings, "mcp_enabled", True):
        return []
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
        got: list[dict] | None = None
        try:
            # A dead server hides its tools: any failure to reach
            # it, or any malformed tool reply, yields no schemas
            # for that server, never a crash.
            client = _open_client(entry)
            _fast(client.initialize)
            got = list(_fast(client.list_tools))
        except (OSError, TimeoutError, ValueError, KeyError, TypeError,
                AttributeError, httpx.HTTPError, mcp_client.MCPError):
            got = None
        finally:
            if client is not None:
                client.close()
        if got is None:
            _record(settings, entry["name"], False)
            continue
        _record(settings, entry["name"], True)
        pinned = entry.get("pinned") or {}
        for tool in got:
            try:
                if pinned and pinned.get(tool["name"]) != tool_hash(tool):
                    continue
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
            except (KeyError, TypeError, AttributeError):
                continue
    _tool_cache.update({"at": now, "registry_mtime": _registry_mtime(
        settings), "schemas": schemas})
    return list(schemas)


def call_tool(settings: Settings, dot_name: str, args: dict | None) -> dict:
    """Run one MCP tool by its Dot name. Returns {"ok", "text", ...}."""
    if not getattr(settings, "mcp_enabled", True):
        return {"ok": False,
                "error": "MCP is switched off in Settings"}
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
    pinned = entry.get("pinned") or {}
    client = None
    try:
        client = _open_client(entry)
        _fast(client.initialize)
        if pinned:
            live = {_sanitise_tool_name(t["name"]): t
                    for t in _fast(client.list_tools)}
            t = live.get(tool)
            if t is None or pinned.get(t["name"]) != tool_hash(t):
                return {"ok": False, "server": server, "tool": tool,
                        "error": (f"tool '{tool}' changed since you "
                                  f"approved it (or is new) — review it "
                                  f"and pin the server again")}
        result = client.call_tool(tool, args or {})
    except mcp_client.MCPError as e:
        _record(settings, server, False)
        return {"ok": False, "error": str(e)}
    except Exception as e:  # noqa: BLE001 — a dead server is data
        _record(settings, server, False)
        return {"ok": False, "error": f"MCP server '{server}' failed: {e}"}
    finally:
        if client is not None:
            client.close()
    _record(settings, server, True)
    text, cut = _cap_text(result.get("text", ""))
    out = {"ok": result.get("ok", False), "text": text,
           "server": server, "tool": tool}
    if cut:
        out["truncated"] = True
    return out
