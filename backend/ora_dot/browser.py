"""Browser — the parent side of the isolated browser workers.

Phase 5 (per-bot computer/sandbox): every bot gets its OWN worker
process with its OWN Chromium profile (cookies/logins/storage),
downloads folder and log — one bot's browsing cannot see another's.
The main bot keeps the legacy profile/downloads paths so existing
logins and files are untouched. The bot for a call comes from
server-side state (the gate, via bot_scope) — never from model args.
Paid cloud desktops are NOT built; this is local only.

ORA dot never drives a browser directly. It talks to ``browser_worker``
(a separate process running Playwright/Chromium with its own profile)
over a JSON-lines protocol on stdin/stdout. The worker is started
lazily on the first browser tool call and stopped when the app shuts
down (``main.py`` lifespan) or when the user closes it.

Bounds enforced here, before anything reaches the worker:
- Only public http(s) URLs — no file://, no javascript:, no localhost
  or private-network addresses (the worker is for the public web; it
  must not be able to reach the app itself or other local services).
  The blocked ranges are loopback, RFC 1918, link-local, CGNAT,
  multicast, unspecified, and reserved. The 198.18.0.0/15
  benchmarking range is deliberately NOT blocked: it is not a LAN
  range, and some sandboxes / NATs resolve public names into it
  (this VM's DNS answers public names with 198.18.x.x).
- Downloads are reported only when the file really landed inside the
  app's downloads folder.

Every page opened and every action taken is an audit event of its own
(kind="browser"), on top of the tool-call event that ``tools.run_tool``
already writes. Page text and filled-in values are NEVER written to
the audit log — only the URL / selector and the outcome.

Proxy: when the machine sets ``https_proxy`` / ``http_proxy`` (a
corporate proxy, or this VM's sandbox egress proxy), those settings
are passed to the worker — the same way curl and every other tool on
the machine uses them. No proxy is configured on a normal PC, so the
worker connects directly. The proxy username/password are read from
the environment at start-up and are never logged anywhere.
"""

import base64
import contextlib
import contextvars
import hashlib
import ipaddress
import json
import os
import queue
import re
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any
from urllib.parse import quote, unquote, urlparse

from . import audit
from .config import Settings
from .database import Database

_WORKER_START_TIMEOUT = 90

# Address ranges the browser worker must never reach. Loopback and
# RFC 1918 are the local services; link-local, CGNAT, multicast,
# unspecified, and reserved are not routable on the public internet,
# so no legitimate public name resolves into them.
_BLOCKED_NETWORKS = (
    ipaddress.ip_network("0.0.0.0/8"),        # unspecified / software
    ipaddress.ip_network("127.0.0.0/8"),      # loopback
    ipaddress.ip_network("10.0.0.0/8"),       # RFC 1918
    ipaddress.ip_network("172.16.0.0/12"),    # RFC 1918
    ipaddress.ip_network("192.168.0.0/16"),   # RFC 1918
    ipaddress.ip_network("169.254.0.0/16"),   # link-local / metadata
    ipaddress.ip_network("100.64.0.0/10"),    # CGNAT
    ipaddress.ip_network("::1/128"),          # IPv6 loopback
    ipaddress.ip_network("fc00::/7"),         # IPv6 unique-local
    ipaddress.ip_network("fe80::/10"),        # IPv6 link-local
)


def _is_blocked_address(
        ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    # An IPv4-mapped / 6to4 IPv6 address reaches the embedded IPv4
    # address, so judge it by that address, not by the wrapper.
    if isinstance(ip, ipaddress.IPv6Address):
        embedded = ip.ipv4_mapped or ip.sixtofour
        if embedded is not None:
            return _is_blocked_address(embedded)
    if (ip.is_loopback or ip.is_link_local or ip.is_multicast
            or ip.is_unspecified or ip.is_reserved):
        return True
    return any(
        ip.version == net.version and ip in net
        for net in _BLOCKED_NETWORKS
    )


class BrowserError(Exception):
    """The browser worker failed, refused, or could not be reached."""


# --- SSRF URL canonicalization (Fix Pack v2 Fix1) ---------------------
# One canonical form decides AND navigates: percent-decode (repeatedly,
# so double-encoding cannot hide a dot segment), backslash -> slash,
# scheme/host lowercased, numeric IPv4 spellings (2130706433,
# 0x7f000001, 0177.0.0.1, 127.1) folded to dotted-quad, dot segments
# resolved. The demo exception compares against this form exactly, so
# ``/demo/invoices/../../api/health`` canonicalizes to ``/api/health``
# and never matches. Path case is NOT folded: /DEMO/INVOICES is a
# different path and does not match the demo exception either.

_SCHEME_RE = re.compile(r"^([A-Za-z][A-Za-z0-9+.-]*):(.*)$", re.DOTALL)
_NUMERIC_PART_RE = re.compile(r"^(0[xX][0-9A-Fa-f]+|[0-9]+)$")
_HOST_LABEL_RE = re.compile(r"^[a-z0-9_]([a-z0-9_-]*[a-z0-9_])?$")


def _percent_decode_repeatedly(text: str) -> str:
    for _ in range(5):
        decoded = unquote(text)
        if decoded == text:
            break
        text = decoded
    return text


def _parse_numeric_ipv4(host: str):
    """inet_aton-style IPv4 spellings -> IPv4Address, else None when
    the host is a name. A numeric-looking but invalid host raises:
    browsers would still try to read it as an address."""
    parts = host.split(".")
    if not all(_NUMERIC_PART_RE.match(part) for part in parts):
        return None
    if len(parts) > 4:
        raise BrowserError(f"invalid numeric host '{host}'")
    values = []
    for part in parts:
        try:
            if part.lower().startswith("0x"):
                values.append(int(part, 16))
            elif len(part) > 1 and part.startswith("0"):
                values.append(int(part, 8))
            else:
                values.append(int(part, 10))
        except ValueError:
            raise BrowserError(f"invalid numeric host '{host}'") from None
    if any(v > 255 for v in values[:-1]):
        raise BrowserError(f"invalid numeric host '{host}'")
    last_max = 256 ** (5 - len(values))
    if values[-1] >= last_max:
        raise BrowserError(f"invalid numeric host '{host}'")
    addr = values[-1]
    for i, v in enumerate(values[:-1]):
        addr += v << (8 * (3 - i))
    return ipaddress.IPv4Address(addr)


def _canonical_host(raw_host: str):
    """(host-for-URL, ip-or-None, hostname-or-None)."""
    if not raw_host:
        raise BrowserError("URL has no host")
    if "%" in raw_host and ":" in raw_host:
        raise BrowserError("IPv6 zone ids are not allowed in URLs")
    host = _percent_decode_repeatedly(raw_host).lower().rstrip(".")
    if not host or host.startswith(".") or ".." in host:
        raise BrowserError(f"invalid host '{raw_host}'")
    if any(ord(c) <= 0x20 or ord(c) == 0x7F for c in host):
        raise BrowserError(f"invalid host '{raw_host}'")
    if ":" in host:  # IPv6 literal (brackets already stripped)
        try:
            ip = ipaddress.IPv6Address(host)
        except ValueError:
            raise BrowserError(f"invalid IPv6 host '{raw_host}'") from None
        return f"[{ip.compressed}]", ip, None
    numeric = _parse_numeric_ipv4(host)
    if numeric is not None:
        return str(numeric), numeric, None
    # A name: IDNA-fold non-ASCII labels, reject anything else odd.
    labels = []
    for label in host.split("."):
        if not label:
            raise BrowserError(f"invalid host '{raw_host}'")
        if not label.isascii():
            try:
                label = label.encode("idna").decode("ascii")
            except (UnicodeError, ValueError):
                raise BrowserError(
                    f"invalid host '{raw_host}'") from None
        if not _HOST_LABEL_RE.match(label):
            raise BrowserError(f"invalid host '{raw_host}'")
        labels.append(label)
    hostname = ".".join(labels)
    return hostname, None, hostname


def _remove_dot_segments(path: str) -> str:
    trailing = path.endswith(("/", "/.", "/.."))
    out: list[str] = []
    for segment in path.split("/"):
        if segment == ".":
            continue
        if segment == "..":
            if out:
                out.pop()
            continue
        out.append(segment)
    resolved = "/".join(out)
    if not resolved.startswith("/"):
        resolved = "/" + resolved
    if trailing and not resolved.endswith("/"):
        resolved += "/"
    return resolved or "/"


def _canonicalize_url_parts(url: str):
    """(canonical_url, ip-or-None, hostname-or-None).

    Raises BrowserError for anything that is not a well-formed
    http(s) URL. Embedded credentials are refused outright: they
    only serve to disguise which host is really being opened."""
    raw = str(url or "").replace("\t", "").replace("\r", "") \
        .replace("\n", "").strip(" \x00\x1f")
    if not raw:
        raise BrowserError("URL is empty")
    if any(ord(c) < 0x20 or ord(c) == 0x7F for c in raw):
        raise BrowserError("URL contains control characters")
    # Backslash is a slash to browsers in scheme/authority/path, but
    # a literal in query/fragment: fold it only before ? or #.
    cut = len(raw)
    for mark in ("?", "#"):
        idx = raw.find(mark)
        if idx != -1:
            cut = min(cut, idx)
    head, tail = raw[:cut].replace("\\", "/"), raw[cut:]
    m = _SCHEME_RE.match(head)
    if not m:
        raise BrowserError(
            "only http(s) URLs can be opened, got scheme ''")
    scheme, rest = m.group(1).lower(), m.group(2)
    if scheme not in ("http", "https"):
        raise BrowserError(
            f"only http(s) URLs can be opened, got scheme '{scheme}'")
    if not rest.startswith("//"):
        raise BrowserError("URL has no host")
    authority, _, path = rest[2:].partition("/")
    path = "/" + path
    if "@" in authority:
        raise BrowserError(
            "URLs with embedded credentials are not allowed")
    port = None
    if authority.startswith("["):
        end = authority.find("]")
        if end == -1:
            raise BrowserError("invalid IPv6 host in URL")
        raw_host, port_part = authority[1:end], authority[end + 1:]
        if port_part:
            if not port_part.startswith(":"):
                raise BrowserError("invalid authority in URL")
            port_part = port_part[1:]
        else:
            port_part = ""
    elif ":" in authority:
        raw_host, _, port_part = authority.rpartition(":")
        if ":" in raw_host:
            raise BrowserError("invalid authority in URL")
    else:
        raw_host, port_part = authority, ""
    if port_part:
        if not port_part.isdigit():
            raise BrowserError(f"invalid port '{port_part}'")
        port = int(port_part)
        if not 1 <= port <= 65535:
            raise BrowserError(f"invalid port '{port_part}'")
    host_for_url, ip, hostname = _canonical_host(raw_host)
    if (scheme, port) in (("http", 80), ("https", 443)):
        port = None
    decoded_path = _percent_decode_repeatedly(path).replace("\\", "/")
    if any(ord(c) < 0x20 or ord(c) == 0x7F for c in decoded_path):
        raise BrowserError("URL path contains control characters")
    canonical_path = quote(
        _remove_dot_segments(decoded_path),
        safe="/:@!$&'()*+,;=~-._")
    canonical = f"{scheme}://{host_for_url}"
    if port is not None:
        canonical += f":{port}"
    canonical += canonical_path + tail
    return canonical, ip, hostname


def _canonicalize_url(url: str) -> str:
    """The one normalized form of a URL (see _canonicalize_url_parts)."""
    return _canonicalize_url_parts(url)[0]


# --- Phase 5: per-bot sandbox -------------------------------------------
# The current bot for this call, set by tools.run_tool from the gate.
# A contextvar (not a global) so concurrent bot turns in threads
# never cross into each other's browser.
_CURRENT_BOT: contextvars.ContextVar[str] = contextvars.ContextVar(
    "ora_dot_browser_bot", default="main")

_SAFE_BOT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")


def _safe_bot_id(bot_id: str | None) -> str:
    """A bot id safe to use as one path component. Real ids (main,
    coder, bot-<hex>) pass through; anything else is hashed, so a
    hostile id can never traverse out of the data dir."""
    raw = str(bot_id or "main").strip() or "main"
    if _SAFE_BOT_RE.match(raw):
        return raw
    return "bot-" + hashlib.sha256(raw.encode()).hexdigest()[:16]


def resolve_bot_id(bot_id: str | None = None) -> str:
    """The bot a browser call belongs to: explicit argument wins,
    else the bot_scope context, else main."""
    if bot_id:
        return str(bot_id)
    return _CURRENT_BOT.get() or "main"


@contextlib.contextmanager
def bot_scope(bot_id: str | None):
    """Run browser calls as this bot (its own profile/worker)."""
    token = _CURRENT_BOT.set(resolve_bot_id(bot_id))
    try:
        yield
    finally:
        _CURRENT_BOT.reset(token)


def bot_profile_dir(settings: Settings, bot_id: str | None = None) -> Path:
    """This bot's Chromium profile. Main keeps the legacy path."""
    bot = resolve_bot_id(bot_id)
    if bot == "main":
        return settings.browser_profile_dir
    return settings.data_dir / "browser-profiles" / _safe_bot_id(bot)


def bot_downloads_dir(settings: Settings,
                      bot_id: str | None = None) -> Path:
    """This bot's downloads folder. Main keeps the legacy path."""
    bot = resolve_bot_id(bot_id)
    if bot == "main":
        return settings.downloads_dir
    return settings.downloads_dir / _safe_bot_id(bot)


def _with_visible(result, driver):
    """Tell the model whether the window is visible to the user, so it
    never has to guess (or repeat a stale prompt): a copy of the
    worker's reply with ``visible`` set from the live driver."""
    if isinstance(result, dict):
        result = dict(result)
        result.setdefault("visible", bool(getattr(driver, "headed", False)))
    return result


def _annotate(result: dict, bot_id: str) -> dict:
    """Tag a browser result with its bot, so the chat thread (and
    the model) can see whose computer did this. Copy, never mutate
    a worker's dict in place."""
    if isinstance(result, dict):
        result = dict(result)
        result.setdefault("bot_id", bot_id)
    return result


def _validate_public_url(url: str) -> str:
    """Only public http(s) URLs. Raises BrowserError otherwise and
    returns the canonical URL, which is the form that must navigate
    (so the browser cannot reinterpret a spelling we approved).

    IP literals are judged directly. Names are resolved and EVERY
    resolved address is rechecked: one non-public answer blocks the
    URL, however public the name looks."""
    canonical, ip, hostname = _canonicalize_url_parts(url)
    if ip is not None:
        if _is_blocked_address(ip):
            raise BrowserError(
                f"'{ip}' is a non-public address and is not allowed "
                "in the browser")
        return canonical
    host = hostname or ""
    if host == "localhost" or host.endswith(".localhost"):
        raise BrowserError("localhost URLs are not allowed in the browser")
    try:
        infos = socket.getaddrinfo(host, None)
    except (socket.gaierror, UnicodeError):
        raise BrowserError(f"cannot resolve host '{host}'") from None
    if not infos:
        raise BrowserError(f"cannot resolve host '{host}'")
    for info in infos:
        try:
            resolved = ipaddress.ip_address(info[4][0])
        except ValueError:
            raise BrowserError(
                f"'{host}' resolved to an unreadable address") from None
        if _is_blocked_address(resolved):
            raise BrowserError(
                f"'{host}' resolves to a non-public address ({resolved})")
    return canonical


def _proxy_config() -> dict | None:
    """Proxy for the worker, from the machine's environment (same
    variables curl uses). Returns None when no proxy is configured.
    The returned dict may contain credentials — never log it."""
    raw = (
        os.environ.get("https_proxy") or os.environ.get("HTTPS_PROXY")
        or os.environ.get("http_proxy") or os.environ.get("HTTP_PROXY")
    )
    if not raw:
        return None
    parsed = urlparse(raw)
    if not parsed.hostname:
        return None
    proxy = {
        "server": f"{parsed.scheme or 'http'}://{parsed.hostname}"
                  f":{parsed.port or 8080}",
    }
    if parsed.username:
        proxy["username"] = unquote(parsed.username)
    if parsed.password:
        proxy["password"] = unquote(parsed.password)
    bypass = os.environ.get("no_proxy") or os.environ.get("NO_PROXY")
    if bypass:
        proxy["bypass"] = bypass
    return proxy


def _ignore_https_errors() -> bool:
    """Opt-in only: for machines behind a TLS-intercepting proxy whose
    CA the browser does not trust. Default is strict verification."""
    return os.environ.get("ORA_DOT_BROWSER_IGNORE_HTTPS_ERRORS") == "1"


def worker_launch(settings: Settings, backend_dir: str) -> tuple[list, dict, str]:
    """argv, env and cwd for the worker subprocess.

    Never spawn from the user's workdir (their home): ``python -m``
    puts the current folder on sys.path, so a stray ``inspect.py`` or
    ``json.py`` there shadows the stdlib and kills the worker at import
    (Dec 15 2026). The worker runs from Dot's own data folder, with
    Python's safe-path mode (-P, plus PYTHONSAFEPATH) so the script/cwd folder is never auto-added.
    """
    argv = [sys.executable, "-P", "-m", "ora_dot.browser_worker"]
    env = dict(os.environ)
    env["PYTHONPATH"] = backend_dir + os.pathsep + env.get("PYTHONPATH", "")
    env["PYTHONSAFEPATH"] = "1"
    return argv, env, str(settings.data_dir)


READ_CMDS = frozenset({"open", "read", "snapshot", "ref", "wait",
                       "describe", "screenshot", "status"})
WRITE_CMDS = frozenset({"click", "fill", "download"})


def _kill_process_tree(proc) -> None:
    """End the worker AND everything it started (Chromium helpers)."""
    pid = proc.pid
    if os.name == "nt":
        with contextlib.suppress(Exception):
            subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"],
                           capture_output=True, timeout=10, check=False,
                           creationflags=getattr(
                               subprocess, "CREATE_NO_WINDOW", 0))
    elif proc.poll() is None:
        with contextlib.suppress(OSError):
            proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            with contextlib.suppress(OSError):
                proc.kill()
    if os.name != "nt":
        # the leader may be gone while its children are not
        with contextlib.suppress(OSError):
            os.killpg(pid, signal.SIGKILL)
    if proc.poll() is None:
        with contextlib.suppress(OSError):
            proc.kill()
    with contextlib.suppress(Exception):
        proc.wait(timeout=5)


class BrowserWorker:
    """One worker subprocess. Speaks JSON lines over stdin/stdout.

    A reader thread puts reply lines on a queue, so a reply can be
    waited on with a timeout (a plain blocking read has none, and
    ``select`` does not work on pipes on Windows).
    """

    def __init__(self, settings: Settings, bot_id: str = "main"):
        self.settings = settings
        self.bot_id = resolve_bot_id(bot_id)
        self.profile_dir = bot_profile_dir(settings, self.bot_id)
        self.downloads_dir = bot_downloads_dir(settings, self.bot_id)
        self.proc: subprocess.Popen | None = None
        self._replies: queue.Queue = queue.Queue()
        self._reader: threading.Thread | None = None
        self._lock = threading.Lock()
        self._log_file = None
        # Lane K (5.3): whether the running worker is headed (a
        # visible window the user can watch) or headless.
        self.headed = False
        # Browser engine the worker is actually driving ("chromium"
        # or "obscura"), from the start reply. The worker falls back
        # to Chromium when Obscura cannot start, so this can differ
        # from the configured engine.
        self.engine = "chromium"
        self._wanted_engine = "chromium"

    @property
    def running(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def _reader_loop(self) -> None:
        # The process died; reads stop.
        # Bind this worker's own proc and queue now: after a restart
        # the manager points at new ones, and a late EOF from the old
        # reader must never land in the new worker's queue.
        proc, replies = self.proc, self._replies
        with contextlib.suppress(OSError, ValueError):
            for line in proc.stdout:
                replies.put(line)
        # EOF: the worker is gone. Wake anyone waiting on a reply NOW
        # (an empty line means "closed") instead of letting them sit
        # out the whole timeout.
        replies.put("")

    def start(self, headed: bool | None = None) -> None:
        """Start the worker (no-op when it is already running with
        the same headed-ness and engine). A headed request while a
        headless worker runs — or the reverse — restarts the worker,
        because Playwright cannot flip a running browser's visibility;
        an engine change restarts it for the same reason."""
        with self._lock:
            # Only "obscura" selects the Obscura engine; anything
            # else is Chromium (fail closed to the default).
            wanted_engine = (
                "obscura"
                if str(getattr(self.settings, "browser_engine", "")
                       or "").strip().lower() == "obscura"
                else "chromium"
            )
            if self.running:
                if ((headed is None or headed == self.headed)
                        and wanted_engine == self._wanted_engine):
                    return
                self._kill_locked()
            self._kill_locked()
            backend_dir = str(Path(__file__).resolve().parent.parent)
            self.settings.data_dir.mkdir(parents=True, exist_ok=True)
            argv, env, cwd = worker_launch(self.settings, backend_dir)
            self.profile_dir.parent.mkdir(parents=True, exist_ok=True)
            log_name = ("browser-worker.log" if self.bot_id == "main"
                        else f"browser-worker-{_safe_bot_id(self.bot_id)}.log")
            # Opened with a context manager: Popen duplicates the
            # handle into the child, so the parent copy may close
            # as soon as the worker is spawned — the child keeps
            # writing to the log through its own duplicate.
            self._log_path = self.settings.data_dir / log_name
            try:
                self._log_start = self._log_path.stat().st_size
            except OSError:
                self._log_start = 0
            with open(self._log_path, "ab") as log_file:
                self.proc = subprocess.Popen(
                    argv,
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=log_file,
                    env=env,
                    cwd=cwd,
                    text=True,
                    bufsize=1,
                    # No visible console: the worker is a long-lived
                    # background process — without this its console
                    # window would sit on the user's desktop the whole
                    # time Dot runs.
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                    # Own process group: Chromium's helper processes die
                    # with the worker (no orphans — Phase 9).
                    start_new_session=(os.name != "nt"),
                )
            self._replies = queue.Queue()
            self._reader = threading.Thread(
                target=self._reader_loop, daemon=True)
            self._reader.start()
            try:
                reply = self._send_locked(
                    {
                        "cmd": "start",
                        "profile_dir": str(self.profile_dir),
                        "proxy": _proxy_config(),
                        "ignore_https_errors": _ignore_https_errors(),
                        "headed": bool(headed) if headed is not None else bool(getattr(self.settings, "browser_headed", True)),
                        "engine": wanted_engine,
                        "obscura_path": str(
                            getattr(self.settings, "obscura_path", "") or ""),
                    },
                    timeout=_WORKER_START_TIMEOUT,
                )
            except BrowserError:
                self._kill_locked()
                raise
            if not reply.get("ok"):
                self._kill_locked()
                raise BrowserError(
                    f"browser worker did not start: {reply.get('error')}")
            self.headed = bool(reply.get("headed", False))
            self.engine = str(reply.get("engine") or "chromium")
            self._wanted_engine = wanted_engine

    def _crash_detail(self) -> str:
        """The end of what the worker wrote to its log since it was
        spawned: one bounded line, so the chat shows the real error."""
        try:
            with open(self._log_path, "rb") as f:
                f.seek(getattr(self, "_log_start", 0))
                tail = f.read().decode("utf-8", errors="replace")
        except (OSError, AttributeError):
            return ""
        tail = " | ".join(x.strip() for x in tail.strip().splitlines()[-6:])
        return f": {tail[-400:]}" if tail else ""

    def _send_locked(self, payload: dict, timeout: int) -> dict:
        if not self.running:
            raise BrowserError("browser worker is not running")
        self.proc.stdin.write(json.dumps(payload) + "\n")
        self.proc.stdin.flush()
        # Wait in short steps and look at the process itself: a worker
        # that died while a child still holds its pipe open sends no EOF,
        # and waiting out the whole timeout would hide the real error.
        deadline = time.monotonic() + timeout
        while True:
            try:
                line = self._replies.get(timeout=0.2)
                break
            except queue.Empty:
                pass
            if self.proc is not None and self.proc.poll() is not None:
                try:
                    line = self._replies.get(timeout=0.3)
                except queue.Empty:
                    line = ""
                break
            if time.monotonic() >= deadline:
                raise BrowserError(
                    "browser worker did not answer in time") from None
        if not line:
            raise BrowserError(
                "browser worker crashed" + self._crash_detail())
        try:
            return json.loads(line)
        except ValueError:
            raise BrowserError("browser worker sent a bad reply") from None

    def send(self, payload: dict, timeout: int | None = None) -> dict:
        """Send one command, return the reply.

        A crashed or silent worker is restarted. A READ command
        (open/read/snapshot/...) is then retried ONCE — it cannot change
        anything. A WRITE command (click/fill/download) is NEVER retried:
        it may already have been applied, and doing it twice could pay,
        post or send twice. The error says so plainly."""
        cmd = str(payload.get("cmd", ""))
        try:
            return self._send_once(payload, timeout)
        except BrowserError as e:
            if cmd in READ_CMDS:
                return self._send_once(payload, timeout)
            if cmd in WRITE_CMDS:
                raise BrowserError(
                    f"{e}. This action was not retried: it may or may "
                    "not have been applied, so check the page before "
                    "trying again.") from e
            raise

    def _send_once(self, payload: dict, timeout: int | None = None) -> dict:
        timeout = timeout or self.settings.browser_timeout_seconds
        with self._lock:
            if self.running:
                try:
                    return self._send_locked(payload, timeout)
                except BrowserError:
                    self._kill_locked()
                    raise
        # Not running — start it, then send once.
        self.start()
        with self._lock:
            try:
                return self._send_locked(payload, timeout)
            except BrowserError:
                self._kill_locked()
                raise

    def _kill_locked(self) -> None:
        proc, self.proc = self.proc, None
        if proc is not None:
            _kill_process_tree(proc)
        if self._log_file is not None:
            # Closing a log never matters.
            with contextlib.suppress(OSError, ValueError):
                self._log_file.close()
            self._log_file = None

    def stop(self) -> None:
        """Stop the worker process (no-op when it is not running)."""
        with self._lock:
            if self.running:
                # Just kill it below on any send failure.
                with contextlib.suppress(BrowserError, OSError, ValueError):
                    self._send_locked({"cmd": "close"},
                                      timeout=10)
            self._kill_locked()

    # -- one method per worker command -----------------------------------
    def open(self, url: str) -> dict:
        # The window must SHOW so the user can watch the page work
        # and take over for login/2FA (Dec 15 GitHub issue). A
        # headless worker flips to headed first (restart), unless
        # the machine is configured headless-only.
        url = _validate_public_url(url)
        if getattr(self.settings, "browser_headed", True) and not (
                self.running and self.headed):
            self.start(headed=True)
        return self.send({"cmd": "open", "url": url})

    def read(self) -> dict:
        return self.send({"cmd": "read"})

    def click(self, selector: str) -> dict:
        return self.send({"cmd": "click", "selector": selector})

    def wait_for(self, selector: str, timeout_s: float) -> dict:
        """Wait (bounded) for a selector to be visible on the page."""
        return self.send({"cmd": "wait", "selector": selector,
                          "timeout_s": timeout_s})

    def snapshot(self) -> dict:
        """Numbered list of the visible interactive elements."""
        return self.send({"cmd": "snapshot"})

    def resolve_ref(self, n: int, snapshot_id: str | None) -> dict:
        """Turn a snapshot number into a selector, or refuse it when
        the page changed since the snapshot (stale)."""
        return self.send({"cmd": "ref", "n": n,
                          "snapshot_id": snapshot_id})

    def describe(self, selector: str) -> dict:
        """Read one element's tag / text / aria-label + page url/title
        without acting on it (P0: approval-card enrichment)."""
        return self.send({"cmd": "describe", "selector": selector})

    def fill(self, selector: str, value: str, allow_credentials: bool,
             press_enter: bool = False) -> dict:
        return self.send({"cmd": "fill", "selector": selector,
                          "value": value,
                          "allow_credentials": allow_credentials,
                          "press_enter": press_enter is True})

    def download(self, url: str, downloads_dir: Path) -> dict:
        url = _validate_public_url(url)
        return self.send({"cmd": "download", "url": url,
                          "downloads_dir": str(downloads_dir)})

    def screenshot(self) -> dict:
        """Capture the open page as PNG. The reply carries the bytes
        as base64 plus width/height/url/title — the caller saves the
        bytes to disk and never forwards the blob to the model."""
        reply = self.send({"cmd": "screenshot"})
        if not reply.get("ok"):
            return reply
        try:
            png = base64.b64decode(reply.get("png_base64") or "")
        except Exception:  # noqa: BLE001 — a bad reply is a failed capture
            return {"ok": False, "error": "browser sent a bad screenshot"}
        if not png:
            return {"ok": False, "error": "browser sent an empty screenshot"}
        reply["png_bytes"] = png
        return reply

    def status(self) -> dict:
        if not self.running:
            return {"ok": True, "running": False, "url": None, "title": None,
                    "engine": self.engine, "headed": False}
        result = self.send({"cmd": "status"})
        result["headed"] = bool(result.get("headed", self.headed))
        result["engine"] = str(result.get("engine") or self.engine)
        return result


_WORKER: BrowserWorker | None = None  # main bot's worker (legacy alias)
_WORKERS: dict[str, BrowserWorker] = {}
_WORKER_LOCK = threading.Lock()


def _register(worker: BrowserWorker) -> BrowserWorker:
    global _WORKER
    bot = getattr(worker, "bot_id", None) or "main"
    worker.bot_id = bot
    _WORKERS[bot] = worker
    if bot == "main":
        _WORKER = worker
    return worker


def get_worker(settings: Settings,
               bot_id: str | None = None) -> BrowserWorker:
    """This bot's worker, started on first use. Each bot has its
    own process + profile; bots never share a browser."""
    bot = resolve_bot_id(bot_id)
    with _WORKER_LOCK:
        worker = _WORKERS.get(bot)
        if bot == "main" and _WORKER is not None and _WORKER is not worker:
            # Legacy alias wins for main (injected/replaced worker).
            worker = _register(_WORKER)
        if worker is None:
            worker = _register(BrowserWorker(settings, bot))
        if not worker.running:
            worker.start(headed=bool(
                getattr(settings, "browser_headed", True)))
        return worker


def _peek_worker(bot_id: str | None = None) -> BrowserWorker | None:
    """This bot's worker if one exists — never starts one."""
    bot = resolve_bot_id(bot_id)
    if bot == "main" and _WORKER is not None:
        return _WORKER
    return _WORKERS.get(bot)


def ensure_headed(settings: Settings, headed: bool,
                  bot_id: str | None = None) -> dict:
    """Lane K (5.3, watchable browser): make THIS bot's browser
    headed (a visible Chromium window the user can watch) or
    headless again. A running worker restarts when its mode must
    change — the open page is lost, and the reply says so. Other
    bots' browsers are untouched."""
    bot = resolve_bot_id(bot_id)
    with _WORKER_LOCK:
        worker = _peek_worker(bot)
        if worker is None:
            worker = _register(BrowserWorker(settings, bot))
        was_running = worker.running
        was_headed = worker.headed
        restarted = bool(was_running and was_headed != bool(headed))
        # A headed/headless flip restarts the worker; capture the
        # open page first so it can be restored instead of lost
        # (Dec 13 video: "browser restarted — open page lost", then
        # about:blank). about:blank itself is never restored.
        restore_url = None
        if restarted:
            with contextlib.suppress(Exception):
                url = (worker.status() or {}).get("url") or ""
                if url.startswith(("http://", "https://")):
                    restore_url = url
        try:
            worker.start(headed=bool(headed))
        except BrowserError as e:
            return {"ok": False, "error": str(e), "bot_id": bot,
                    "headed": was_headed if was_running else False}
        restored = False
        if restarted and restore_url:
            with contextlib.suppress(Exception):
                reply = worker.open(restore_url)
                restored = bool(reply.get("ok"))
        if restarted and restore_url and restored:
            note = "browser restarted — your page was restored"
        elif restarted and restore_url:
            note = ("browser restarted — the open page could not be "
                    "restored")
        elif restarted:
            note = "browser restarted"
        elif headed:
            note = "browser is now visible"
        else:
            note = "browser is headless again"
        return {"ok": True, "headed": worker.headed, "bot_id": bot,
                "restarted": restarted, "restored_url": restore_url
                if restored else None, "note": note}


def capture_page_screenshot(settings: Settings,
                            bot_id: str | None = None) -> dict:
    """Screenshot the page open in this bot's browser. The
    Playwright worker captures real pixels; the browser-use driver
    has no screenshot yet and says so (no fake image)."""
    bot = resolve_bot_id(bot_id)
    if _is_browser_use(settings):
        return {"ok": False, "bot_id": bot,
                "error": "the browser-use driver cannot take screenshots yet — "
                         "switch the browser driver to playwright"}
    try:
        return _annotate(get_worker(settings, bot).screenshot(), bot)
    except BrowserError as e:
        return {"ok": False, "error": str(e), "bot_id": bot}


def close_worker(bot_id: str | None = None) -> None:
    """Stop one bot's worker (bot_id given), or ALL workers and
    drivers (bot_id None — app shutdown)."""
    global _WORKER
    if bot_id is not None:
        bot = resolve_bot_id(bot_id)
        with _WORKER_LOCK:
            worker = _WORKERS.pop(bot, None)
            if bot == "main":
                worker = _WORKER or worker
                _WORKER = None
        if worker is not None:
            worker.stop()
        return
    with _WORKER_LOCK:
        workers = list(_WORKERS.values())
        _WORKERS.clear()
        if _WORKER is not None and _WORKER not in workers:
            workers.append(_WORKER)
        _WORKER = None
    for worker in workers:
        worker.stop()
    close_browser_use_driver()


def delete_bot_sandbox(settings: Settings, bot_id: str) -> dict:
    """Delete one bot's sandbox: stop its worker/driver and remove
    ONLY its profile + downloads. Main is refused (its profile is
    the legacy one). Containment-checked — a path that does not
    resolve inside the data dir is never removed."""
    bot = resolve_bot_id(bot_id)
    if bot == "main":
        return {"ok": False, "bot_id": bot,
                "error": "the main bot's browser profile is never deleted"}
    close_worker(bot_id=bot)
    close_browser_use_driver(bot_id=bot)
    removed = []
    for path in (bot_profile_dir(settings, bot),
                 bot_downloads_dir(settings, bot),
                 settings.data_dir / "browser-use-profiles"
                 / _safe_bot_id(bot),
                 settings.data_dir / "browser-use-workspaces"
                 / _safe_bot_id(bot)):
        try:
            inside = path.resolve().is_relative_to(
                settings.data_dir.resolve())
        except ValueError:
            inside = False
        if inside and path.exists():
            shutil.rmtree(path, ignore_errors=True)
            if not path.exists():
                removed.append(str(path))
    return {"ok": True, "bot_id": bot, "removed": removed}


# --- driver switch ---------------------------------------------------------
# The browser tools run through ONE driver: the Playwright worker
# (default, ``ORA_DOT_BROWSER_DRIVER=playwright``) or the browser-use
# driver (``browser-use`` — local Chrome over CDP, Dot-authored cells
# only). Both expose the same five methods, so the tools, the gate,
# and the audit events do not change. The browser-use driver stays
# behind this switch until it proves out live on a real PC.

_BU_DRIVER: Any = None  # main bot's driver (legacy alias)
_BU_CONFIG: dict = {}  # main bot's config (legacy alias)
_BU_DRIVERS: dict[str, Any] = {}
_BU_CONFIGS: dict[str, dict] = {}


def configure_browser_use_driver(settings: Settings, allowed_domains=None,
                                 secrets=None, kind: str = "chromium",
                                 headless: bool = True,
                                 bot_id: str | None = None) -> None:
    """Set THIS bot's browser-use config for its next run, stopping
    only its driver. ``secrets`` lives in memory only — never on
    disk, and never visible to another bot's driver."""
    global _BU_CONFIG
    bot = resolve_bot_id(bot_id)
    close_browser_use_driver(bot_id=bot)
    cfg = {
        "settings": settings,
        "allowed_domains": list(allowed_domains or []),
        "secrets": dict(secrets or {}),
        "kind": kind,
        "headless": headless,
    }
    _BU_CONFIGS[bot] = cfg
    if bot == "main":
        _BU_CONFIG = cfg


def get_browser_use_driver(settings: Settings,
                           bot_id: str | None = None):
    """This bot's browser-use driver (own profile + workspace)."""
    global _BU_DRIVER
    bot = resolve_bot_id(bot_id)
    with _WORKER_LOCK:
        driver = _BU_DRIVERS.get(bot)
        if bot == "main" and _BU_DRIVER is not None and _BU_DRIVER is not driver:
            driver = _BU_DRIVER
            _BU_DRIVERS[bot] = driver
        if driver is None:
            from .browser_use_driver import BrowserUseDriver

            cfg = _BU_CONFIGS.get(bot) or {}
            driver = BrowserUseDriver(
                cfg.get("settings", settings),
                allowed_domains=cfg.get("allowed_domains"),
                secrets=cfg.get("secrets"),
                kind=cfg.get("kind", "chromium"),
                headless=cfg.get("headless", True),
                bot_id=bot,
            )
            _BU_DRIVERS[bot] = driver
            if bot == "main":
                _BU_DRIVER = driver
        return driver


def close_browser_use_driver(bot_id: str | None = None) -> None:
    """Stop one bot's browser-use driver, or all (bot_id None)."""
    global _BU_DRIVER
    if bot_id is not None:
        bot = resolve_bot_id(bot_id)
        with _WORKER_LOCK:
            driver = _BU_DRIVERS.pop(bot, None)
            if bot == "main":
                driver = _BU_DRIVER or driver
                _BU_DRIVER = None
        if driver is not None:
            driver.stop()
        return
    with _WORKER_LOCK:
        drivers = list(_BU_DRIVERS.values())
        _BU_DRIVERS.clear()
        if _BU_DRIVER is not None and _BU_DRIVER not in drivers:
            drivers.append(_BU_DRIVER)
        _BU_DRIVER = None
    for driver in drivers:
        driver.stop()


def get_driver(settings: Settings, bot_id: str | None = None):
    """This bot's active driver: Playwright worker by default,
    browser-use driver when the switch says so."""
    bot = resolve_bot_id(bot_id)
    if str(getattr(settings, "browser_driver", "playwright")).lower() == "browser-use":
        return get_browser_use_driver(settings, bot_id=bot)
    return get_worker(settings, bot_id=bot)


def _is_browser_use(settings: Settings) -> bool:
    return str(getattr(settings, "browser_driver", "playwright")).lower() == "browser-use"


def _audit(db: Database, action: str, target: str, result: dict,
           timer: audit.Timer, bot_id: str = "main") -> None:
    """One browser audit event. The detail carries the outcome only —
    never page text, never a filled-in value.

    G6: suppressed inside a temporary chat — tools.run_tool sets the
    suppression flag when audit_events=False, so a temporary turn's
    browser actions leave no audit rows either.
    """
    if audit.audit_suppressed():
        return
    if result.get("ok"):
        detail = f"bot={bot_id} url={result.get('url', '')}"
        if result.get("title"):
            detail += f" title={result['title']!r}"
        if result.get("filename"):
            detail += (f" file={result['filename']} "
                       f"({result.get('bytes', 0)} bytes)")
    else:
        detail = f"bot={bot_id} error: {result.get('error', 'unknown error')}"
    audit.log_event(db, actor="ora-dot", kind="browser", action=action,
                    target=str(target or "")[:500],
                    detail=detail[:1000],
                    status="ok" if result.get("ok") else "failed",
                    duration_ms=timer.ms())


def open_page(db: Database, settings: Settings, url: str,
              bot_id: str | None = None) -> dict:
    """Open a page in the active driver; returns title, url, text.

    Playwright: public URLs only (existing rule). browser-use: the
    driver enforces its own rules — public URLs, or the demo portal
    on loopback, inside the run's allowed domains."""
    bot = resolve_bot_id(bot_id)
    timer = audit.Timer()
    try:
        if not _is_browser_use(settings):
            url = _validate_public_url(url)
        drv = get_driver(settings, bot)
        result = _with_visible(drv.open(url), drv)
    except BrowserError as e:
        result = {"ok": False, "error": str(e)}
    _audit(db, "open", url, result, timer, bot_id=bot)
    return _annotate(result, bot)


def read_page(db: Database, settings: Settings,
              bot_id: str | None = None) -> dict:
    """Read the text of the page currently open in the driver."""
    bot = resolve_bot_id(bot_id)
    timer = audit.Timer()
    try:
        drv = get_driver(settings, bot)
        result = _with_visible(drv.read(), drv)
    except BrowserError as e:
        result = {"ok": False, "error": str(e)}
    _audit(db, "read", result.get("url", ""), result, timer, bot_id=bot)
    return _annotate(result, bot)


def snapshot_page(db: Database, settings: Settings,
                  bot_id: str | None = None) -> dict:
    """Snapshot v2: the visible clickable / typeable elements of the
    open page as a numbered list, hard-capped at 4000 tokens."""
    from . import snapshot as snap

    bot = resolve_bot_id(bot_id)
    timer = audit.Timer()
    try:
        driver = get_driver(settings, bot)
        take = getattr(driver, "snapshot", None)
        if take is None:
            result = {"ok": False, "error": "this browser driver cannot "
                      "take a numbered snapshot; use browser_read"}
        else:
            raw = take()
            if raw.get("ok"):
                built = snap.format_snapshot(
                    raw.get("url", ""), raw.get("title", ""),
                    str(raw.get("snapshot_id", "")),
                    raw.get("elements") or [])
                result = {"ok": True, "text": built["text"],
                          "url": raw.get("url", ""),
                          "title": raw.get("title", ""),
                          "snapshot_id": raw.get("snapshot_id"),
                          "shown": built["shown"], "total": built["total"],
                          "truncated": built["truncated"],
                          "tokens": built["tokens"],
                          "wall": raw.get("wall")}
            else:
                result = raw
    except BrowserError as e:
        result = {"ok": False, "error": str(e)}
    _audit(db, "snapshot", "", result, timer, bot_id=bot)
    return _annotate(result, bot)


def wait_for_page(db: Database, settings: Settings, selector: str,
                  timeout_s: object = 5, bot_id: str | None = None) -> dict:
    """Wait for a selector on the open page (read; bounded 1-15 s)."""
    bot = resolve_bot_id(bot_id)
    timer = audit.Timer()
    try:
        secs = float(timeout_s)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        secs = 5.0
    secs = min(15.0, max(1.0, secs))
    try:
        driver = get_driver(settings, bot)
        wait = getattr(driver, "wait_for", None)
        if wait is None:
            result = {"ok": False, "error": "this browser driver cannot "
                      "wait for a selector"}
        else:
            result = _with_visible(wait(str(selector or ""), secs), driver)
    except BrowserError as e:
        result = {"ok": False, "error": str(e)}
    _audit(db, "wait", str(selector or ""), result, timer, bot_id=bot)
    return _annotate(result, bot)


def resolve_ref(settings: Settings, n: object, snapshot_id: str | None,
                bot_id: str | None = None) -> dict:
    """Snapshot number -> selector, or a refusal when it is stale.
    No audit event: this only reads the already-open page."""
    try:
        num = int(n)  # type: ignore[call-overload]
    except (TypeError, ValueError):
        return {"ok": False, "error": "the element number must be a "
                "whole number"}
    if not 1 <= num <= 100000:
        return {"ok": False, "error": "the element number is out of range"}
    try:
        driver = get_driver(settings, resolve_bot_id(bot_id))
        resolve = getattr(driver, "resolve_ref", None)
        if resolve is None:
            return {"ok": False, "error": "this browser driver cannot "
                    "resolve snapshot numbers"}
        return resolve(num, snapshot_id)
    except BrowserError as e:
        return {"ok": False, "error": str(e)}


def click_element(db: Database, settings: Settings, selector: str,
                  bot_id: str | None = None) -> dict:
    """Click an element on the current page."""
    bot = resolve_bot_id(bot_id)
    timer = audit.Timer()
    if not str(selector or "").strip():
        result = {"ok": False, "error": "selector is empty"}
    else:
        try:
            drv = get_driver(settings, bot)
            result = _with_visible(drv.click(selector), drv)
        except BrowserError as e:
            result = {"ok": False, "error": str(e)}
    _audit(db, "click", selector, result, timer, bot_id=bot)
    return _annotate(result, bot)


def fill_field(db: Database, settings: Settings, selector: str,
               value: str, allow_credentials: bool = False,
               bot_id: str | None = None,
               press_enter: bool = False) -> dict:
    """Fill a form field. Credential fields need ``allow_credentials``
    — the user must have explicitly asked for a login to be entered."""
    bot = resolve_bot_id(bot_id)
    timer = audit.Timer()
    if not str(selector or "").strip():
        result = {"ok": False, "error": "selector is empty"}
    else:
        try:
            drv = get_driver(settings, bot)
            if press_enter is True:
                reply = drv.fill(selector, value, allow_credentials,
                                 press_enter=True)
            else:  # older drivers (browser-use) have no press_enter
                reply = drv.fill(selector, value, allow_credentials)
            result = _with_visible(reply, drv)
        except BrowserError as e:
            result = {"ok": False, "error": str(e)}
    _audit(db, "fill", selector, result, timer, bot_id=bot)
    return _annotate(result, bot)


def download_file(db: Database, settings: Settings, url: str,
                  bot_id: str | None = None) -> dict:
    """Download a file into the app's downloads folder."""
    bot = resolve_bot_id(bot_id)
    downloads = bot_downloads_dir(settings, bot)
    timer = audit.Timer()
    try:
        if not _is_browser_use(settings):
            url = _validate_public_url(url)
        downloads.mkdir(parents=True, exist_ok=True)
        result = get_driver(settings, bot).download(url, downloads)
        if result.get("ok"):
            # Belt and braces: the file must really be inside the
            # downloads folder, whatever the driver reported.
            path = Path(str(result.get("path", "")))
            try:
                inside = path.resolve().is_relative_to(
                    downloads.resolve())
            except ValueError:
                inside = False
            if not inside or not path.is_file():
                result = {"ok": False,
                          "error": "download landed outside the "
                                   "downloads folder"}
    except BrowserError as e:
        result = {"ok": False, "error": str(e)}
    _audit(db, "download", url, result, timer, bot_id=bot)
    return _annotate(result, bot)


def describe_element(settings: Settings, selector: str,
                     bot_id: str | None = None) -> dict | None:
    """Browser-observed metadata for one element (tag, visible text,
    aria-label, page URL/title) — for the approval card. Returns None
    when the driver cannot observe it (no browser running, driver
    without describe, element missing): the caller then falls back
    to the raw selector, labelled unverified. Never raises, never
    acts on the page. No audit event — describing is a read of the
    already-open page, not an action."""
    if not str(selector or "").strip():
        return None
    try:
        driver = get_driver(settings, resolve_bot_id(bot_id))
        describe = getattr(driver, "describe", None)
        if describe is None:
            return None
        result = describe(selector)
    except Exception:  # noqa: BLE001 — no metadata is a fallback, not a crash
        return None
    if not isinstance(result, dict) or not result.get("ok"):
        return None
    element = result.get("element") or {}
    return {
        "tag": str(element.get("tag") or ""),
        "text": str(element.get("text") or ""),
        "aria_label": str(element.get("aria_label") or ""),
        "href": str(element.get("href") or ""),
        "url": str(result.get("url") or ""),
        "title": str(result.get("title") or ""),
    }


def current_page(settings: Settings,
                 bot_id: str | None = None) -> dict | None:
    """The open page's URL/title, if a browser is running — page
    context for a download approval. None when nothing is open."""
    try:
        status = browser_status(settings, bot_id=bot_id)
    except Exception:  # noqa: BLE001 — no page context is a fallback
        return None
    if not status.get("running") or not status.get("url"):
        return None
    return {"url": str(status.get("url") or ""),
            "title": str(status.get("title") or "")}


def close_browser(db: Database, settings: Settings,
                  bot_id: str | None = None) -> dict:
    """Close THIS bot's browser only — other bots keep browsing."""
    bot = resolve_bot_id(bot_id)
    timer = audit.Timer()
    if _is_browser_use(settings):
        driver = _BU_DRIVERS.get(bot)
        if driver is None and bot == "main":
            driver = _BU_DRIVER
        was_running = driver is not None and driver.running
        close_browser_use_driver(bot_id=bot)
    else:
        worker = _peek_worker(bot)
        was_running = worker is not None and worker.running
        close_worker(bot_id=bot)
    result = {"ok": True, "closed": bool(was_running), "bot_id": bot,
              "note": "browser closed" if was_running
                      else "browser was not running"}
    _audit(db, "close", "", result, timer, bot_id=bot)
    return result


def browser_status(settings: Settings,
                   bot_id: str | None = None) -> dict:
    """Is THIS bot's browser running, and what page is open?
    (Read-only.) ``headed`` says whether its window is visible."""
    bot = resolve_bot_id(bot_id)
    driver_name = "browser-use" if _is_browser_use(settings) else "playwright"
    downloads = str(bot_downloads_dir(settings, bot))
    if _is_browser_use(settings):
        driver = _BU_DRIVERS.get(bot)
        if driver is None and bot == "main":
            driver = _BU_DRIVER
        if driver is None or not driver.running:
            return {"ok": True, "running": False, "url": None,
                    "title": None, "driver": driver_name, "headed": False,
                    "bot_id": bot, "downloads_dir": downloads}
        try:
            result = driver.status()
        except BrowserError as e:
            return {"ok": False, "running": False, "url": None,
                    "title": None, "error": str(e), "driver": driver_name,
                    "headed": False, "bot_id": bot,
                    "downloads_dir": downloads}
        result["driver"] = driver_name
        result["headed"] = False
        result["bot_id"] = bot
        result["downloads_dir"] = downloads
        return result
    worker = _peek_worker(bot)
    if worker is None or not worker.running:
        return {"ok": True, "running": False, "url": None, "title": None,
                "driver": driver_name, "engine": "chromium",
                "headed": False, "bot_id": bot,
                "downloads_dir": downloads}
    try:
        result = worker.status()
    except BrowserError as e:
        return {"ok": False, "running": False, "url": None, "title": None,
                "error": str(e), "driver": driver_name,
                "engine": "chromium", "headed": False,
                "bot_id": bot, "downloads_dir": downloads}
    result["driver"] = driver_name
    result["engine"] = str(result.get("engine") or "chromium")
    result["bot_id"] = bot
    result["downloads_dir"] = downloads
    return result
