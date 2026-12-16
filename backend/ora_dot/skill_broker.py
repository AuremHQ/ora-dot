"""Skill broker + isolation, minimal (Self-Ability Plan v3, F1.5, P1/P14).

Rule: a forged skill never touches the outside world directly. It runs
as an isolated subprocess with a scrubbed environment (no token, no key,
no vault path) and its only channel out is JSON-lines IPC to this
broker. The broker IS the guard pipeline for skill calls: every single
call is checked against the skill's manifest (tool, file roots, domains,
shell argv prefixes) before anything executes, rate-limited per skill,
and every response is secret-masked before it crosses back.

Credentials (P14): the skill names a credential *reference* from its
manifest; the broker resolves the secret broker-side (vault) at call
time and injects it into the outbound request itself. The secret never
enters the skill process, its environment, the IPC messages, a log, or
an error string. A skill that tries to supply its own Authorization /
Cookie header, or a credential ref outside its manifest, is blocked.

Timeout / cancel: each run has a per-call deadline (default 30 s).
On timeout or cancel the whole process tree is killed (POSIX process
group / Windows ``taskkill /T /F``), so a skill cannot leave a child
behind.

Scope note (F1.5 only): this module is the broker + isolation floor.
Registering forged skills, the forge loop, and approval cards are
later phases (F2+); nothing here registers a skill.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlparse

from . import secret_shapes

DEFAULT_TIMEOUT_S = 30
DEFAULT_RATE_LIMIT = 60
DEFAULT_RATE_WINDOW_S = 60.0
_MAX_FILE_BYTES = 1_000_000
_MAX_IPC_LINE = 1_000_000

# Environment keys a skill process may see. Everything else — tokens,
# keys, vault paths, proxy credentials — is stripped. Windows needs a
# few system keys for Python itself to start.
_ENV_ALLOWLIST = (
    "PATH", "LANG", "LC_ALL", "TZ",
    "SystemRoot", "WINDIR", "TEMP", "TMP", "PATHEXT", "COMSPEC",
    "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE",
)

# Headers a skill may never set itself: credentials are broker-injected.
_FORBIDDEN_HEADERS = frozenset(
    {"authorization", "cookie", "x-api-key", "proxy-authorization"})


class BrokerError(Exception):
    """Internal broker failure. Message must stay secret-free."""


@dataclass(frozen=True)
class Manifest:
    """What one forged skill is allowed to reach. Deny by default."""

    name: str
    tools: frozenset = frozenset()
    file_roots: tuple = ()          # tuple[Path, ...]
    domains: frozenset = frozenset()  # exact hostnames, lowercase
    shell_commands: tuple = ()      # tuple[tuple[str, ...], ...] argv prefixes
    credential_refs: dict = field(default_factory=dict)  # name -> vault login id


def _blocked(reason: str) -> dict:
    return {"ok": False, "error": "manifest_blocked", "detail": reason}


def _mask_value(value, secrets=()):
    """Secret-mask any JSON-able value before it crosses IPC / a log."""
    if isinstance(value, str):
        out = secret_shapes.mask(value)
        for secret in secrets:
            if secret:
                out = out.replace(secret, secret_shapes.SECRET_MASK)
        return out
    if isinstance(value, dict):
        return {k: _mask_value(v, secrets) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_mask_value(v, secrets) for v in value]
    return value


def vault_credential_resolver(db, data_dir):
    """Broker-side resolver backed by the existing vault.

    Returns a callable ``login_id -> secret | None``. The secret is read
    from the vault at call time, in broker memory only (vault.py
    ``login_secret`` contract: in-memory only, never a response/log).
    """
    from . import vault  # lazy: broker import must not need the DB stack

    def resolve(login_id):
        got = vault.login_secret(db, Path(data_dir), int(login_id))
        return got[2] if got else None

    return resolve


def _default_http_transport(method, url, headers, body):
    req = urllib.request.Request(
        url, method=method, headers=headers,
        data=body.encode("utf-8") if isinstance(body, str) else body)
    with urllib.request.urlopen(req, timeout=DEFAULT_TIMEOUT_S) as resp:
        raw = resp.read(_MAX_FILE_BYTES).decode("utf-8", "replace")
    try:
        return resp.status, json.loads(raw)
    except ValueError:
        return resp.status, raw


class SkillBroker:
    """Guard pipeline for one skill's tool calls.

    ``credential_resolver(login_id) -> secret | None`` and
    ``http_transport(method, url, headers, body) -> (status, body)``
    are injected so tests (and the vault) stay outside the skill.
    """

    def __init__(self, manifest: Manifest, credential_resolver=None,
                 http_transport=None, rate_limit=DEFAULT_RATE_LIMIT,
                 rate_window_s=DEFAULT_RATE_WINDOW_S, clock=time.monotonic):
        self.manifest = manifest
        self._resolve = credential_resolver
        self._http = http_transport or _default_http_transport
        self._rate_limit = rate_limit
        self._rate_window_s = rate_window_s
        self._clock = clock
        self._call_times = deque()
        self._lock = threading.Lock()

    # -- guard pipeline -------------------------------------------------
    def call(self, tool: str, args: dict | None = None) -> dict:
        """One brokered tool call. Always returns a secret-free dict."""
        args = args or {}
        if not isinstance(args, dict):
            return _blocked("args must be an object")
        with self._lock:
            now = self._clock()
            while self._call_times and \
                    now - self._call_times[0] >= self._rate_window_s:
                self._call_times.popleft()
            if len(self._call_times) >= self._rate_limit:
                return {"ok": False, "error": "rate_limited",
                        "detail": f"skill {self.manifest.name} rate limit"}
            self._call_times.append(now)
        if tool not in self.manifest.tools:
            return _blocked(f"tool {tool!r} not in manifest")
        handler = {
            "file_read": self._file_read,
            "file_write": self._file_write,
            "http_request": self._http_request,
            "shell_run": self._shell_run,
        }.get(tool)
        if handler is None:
            return _blocked(f"tool {tool!r} has no broker handler")
        try:
            result = handler(args)
        except BrokerError as exc:
            return {"ok": False, "error": "broker_error",
                    "detail": secret_shapes.mask(str(exc))}
        except Exception as exc:  # never leak args/secrets via exceptions
            return {"ok": False, "error": "broker_error",
                    "detail": type(exc).__name__}
        if isinstance(result, dict) and result.get("ok") is False:
            return _mask_value(result)
        return {"ok": True, "result": _mask_value(result)}

    def _checked_path(self, raw) -> Path | None:
        if not isinstance(raw, str) or not raw:
            return None
        try:
            path = Path(raw).resolve()
        except (OSError, ValueError):
            return None
        for root in self.manifest.file_roots:
            root_resolved = Path(root).resolve()
            if path == root_resolved or root_resolved in path.parents:
                return path
        return None

    def _file_read(self, args):
        path = self._checked_path(args.get("path"))
        if path is None:
            return _blocked("path outside manifest file roots")
        data = path.read_bytes()[:_MAX_FILE_BYTES]
        return {"content": data.decode("utf-8", "replace")}

    def _file_write(self, args):
        path = self._checked_path(args.get("path"))
        if path is None:
            return _blocked("path outside manifest file roots")
        content = args.get("content", "")
        if not isinstance(content, str):
            return _blocked("content must be text")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        return {"written": len(content)}

    def _http_request(self, args):
        url = args.get("url", "")
        parsed = urlparse(url) if isinstance(url, str) else None
        host = (parsed.hostname or "").lower() if parsed else ""
        if parsed is None or parsed.scheme not in ("http", "https") \
                or host not in self.manifest.domains:
            return _blocked("domain outside manifest")
        headers = {}
        for key, value in (args.get("headers") or {}).items():
            if str(key).lower() in _FORBIDDEN_HEADERS:
                return _blocked("credential headers are broker-injected only")
            headers[str(key)] = str(value)
        secret = None
        cred_name = args.get("credential")
        if cred_name is not None:
            if cred_name not in self.manifest.credential_refs:
                return _blocked("credential ref outside manifest")
            if self._resolve is None:
                return {"ok": False, "error": "broker_error",
                        "detail": "no credential resolver configured"}
            secret = self._resolve(self.manifest.credential_refs[cred_name])
            if not secret:
                return {"ok": False, "error": "broker_error",
                        "detail": "credential unavailable"}
            headers["Authorization"] = f"Bearer {secret}"
        method = str(args.get("method", "GET")).upper()
        status, body = self._http(method, url, headers, args.get("body"))
        # Mask with the live secret too: even if the far end echoes the
        # credential back, it cannot cross IPC into the skill.
        return _mask_value({"status": status, "body": body},
                           secrets=(secret,) if secret else ())

    def _shell_run(self, args):
        argv = args.get("argv")
        if not isinstance(argv, list) or not argv \
                or not all(isinstance(a, str) for a in argv):
            return _blocked("argv must be a non-empty list of strings")
        allowed = any(
            tuple(argv[:len(prefix)]) == tuple(prefix)
            and Path(argv[0]).name == Path(prefix[0]).name
            for prefix in self.manifest.shell_commands if prefix)
        if not allowed:
            return _blocked("shell command outside manifest")
        proc = subprocess.run(  # argv list, never shell=True
            argv, capture_output=True, text=True,
            timeout=DEFAULT_TIMEOUT_S, env=scrubbed_env())
        return {"returncode": proc.returncode,
                "stdout": proc.stdout[:_MAX_FILE_BYTES],
                "stderr": proc.stderr[:_MAX_FILE_BYTES]}


def scrubbed_env(extra: dict | None = None) -> dict:
    """Environment for a skill process: allowlist only, zero secrets."""
    env = {k: os.environ[k] for k in _ENV_ALLOWLIST if k in os.environ}
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    if extra:
        for key, value in extra.items():
            if key in _ENV_ALLOWLIST:
                env[key] = value
    return env


def kill_process_tree(proc: subprocess.Popen) -> None:
    """Kill proc and every child it spawned. Best-effort, never raises."""
    if proc.poll() is not None:
        return
    try:
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                capture_output=True, timeout=10)
        else:
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
    except (OSError, subprocess.SubprocessError):
        try:
            proc.kill()
        except OSError:
            pass
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        pass


def run_skill(entry: Path | str, broker: SkillBroker,
              timeout_s: float = DEFAULT_TIMEOUT_S,
              cancel_event: threading.Event | None = None,
              payload: dict | None = None) -> dict:
    """Run one forged skill isolated; serve its IPC tool calls.

    Protocol (JSON lines): skill -> {"type":"tool_call","id":n,
    "tool":...,"args":{...}} ; broker -> {"type":"tool_result",...}.
    Skill finishes with {"type":"result","result":...}. The deadline
    covers the whole run; on timeout/cancel the process tree is killed.
    """
    entry = Path(entry)
    if not entry.is_file():
        return {"ok": False, "error": "broker_error",
                "detail": "skill entry not found"}
    deadline = time.monotonic() + timeout_s
    with tempfile.TemporaryDirectory(prefix="ora-skill-") as sandbox:
        popen_kwargs = {}
        if os.name != "nt":
            popen_kwargs["start_new_session"] = True  # own process group
        proc = subprocess.Popen(
            [sys.executable, "-I", str(entry)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, text=True, encoding="utf-8",
            cwd=sandbox, env=scrubbed_env(), **popen_kwargs)
        lines: deque = deque()
        reader_done = threading.Event()

        def _reader():
            try:
                for line in proc.stdout:
                    if len(line) <= _MAX_IPC_LINE:
                        lines.append(line)
            except (OSError, ValueError):
                pass
            finally:
                reader_done.set()

        threading.Thread(target=_reader, daemon=True).start()
        try:
            if payload is not None:
                proc.stdin.write(json.dumps(
                    {"type": "payload", "payload": _mask_value(payload)})
                    + "\n")
                proc.stdin.flush()
            while True:
                if cancel_event is not None and cancel_event.is_set():
                    kill_process_tree(proc)
                    return {"ok": False, "error": "cancelled"}
                if time.monotonic() >= deadline:
                    kill_process_tree(proc)
                    return {"ok": False, "error": "timeout",
                            "detail": f"exceeded {timeout_s}s, tree killed"}
                if lines:
                    line = lines.popleft().strip()
                    if not line:
                        continue
                    try:
                        msg = json.loads(line)
                    except ValueError:
                        continue  # skill noise on stdout is not IPC
                    if not isinstance(msg, dict):
                        continue
                    if msg.get("type") == "result":
                        return {"ok": True,
                                "result": _mask_value(msg.get("result"))}
                    if msg.get("type") == "tool_call":
                        resp = broker.call(msg.get("tool", ""),
                                           msg.get("args") or {})
                        reply = {"type": "tool_result",
                                 "id": msg.get("id"), **resp}
                        try:
                            proc.stdin.write(
                                json.dumps(_mask_value(reply)) + "\n")
                            proc.stdin.flush()
                        except (OSError, ValueError):
                            kill_process_tree(proc)
                            return {"ok": False, "error": "broker_error",
                                    "detail": "skill IPC closed"}
                    continue
                if reader_done.is_set() and proc.poll() is not None:
                    stderr = ""
                    try:
                        stderr = proc.stderr.read()[:2000]
                    except (OSError, ValueError):
                        pass
                    return {"ok": False, "error": "skill_exited",
                            "detail": secret_shapes.mask(stderr.strip())}
                time.sleep(0.01)
        finally:
            if proc.poll() is None:
                kill_process_tree(proc)
