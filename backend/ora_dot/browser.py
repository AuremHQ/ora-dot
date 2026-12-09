"""Browser — the parent side of the isolated browser worker.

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
import ipaddress
import json
import os
import queue
import socket
import subprocess
import sys
import threading
from pathlib import Path
from urllib.parse import unquote, urlparse

from . import audit
from .config import Settings
from .database import Database

_WORKER_START_TIMEOUT = 90

# Address ranges the browser worker must never reach. Loopback and
# RFC 1918 are the local services; link-local, CGNAT, multicast,
# unspecified, and reserved are not routable on the public internet,
# so no legitimate public name resolves into them.
_BLOCKED_NETWORKS = (
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("100.64.0.0/10"),  # CGNAT
    ipaddress.ip_network("fc00::/7"),
)


def _is_blocked_address(ip: ipaddress._BaseAddress) -> bool:
    if (ip.is_loopback or ip.is_link_local or ip.is_multicast
            or ip.is_unspecified or ip.is_reserved):
        return True
    return any(
        ip.version == net.version and ip in net
        for net in _BLOCKED_NETWORKS
    )


class BrowserError(Exception):
    """The browser worker failed, refused, or could not be reached."""


def _validate_public_url(url: str) -> None:
    """Only public http(s) URLs. Raises BrowserError otherwise."""
    parsed = urlparse(str(url or ""))
    if parsed.scheme not in ("http", "https"):
        raise BrowserError(
            f"only http(s) URLs can be opened, got scheme '{parsed.scheme}'")
    host = parsed.hostname
    if not host:
        raise BrowserError("URL has no host")
    if host == "localhost" or host.endswith(".localhost"):
        raise BrowserError("localhost URLs are not allowed in the browser")
    try:
        infos = socket.getaddrinfo(host, None)
    except socket.gaierror:
        raise BrowserError(f"cannot resolve host '{host}'") from None
    for info in infos:
        try:
            ip = ipaddress.ip_address(info[4][0])
        except ValueError:
            continue
        if _is_blocked_address(ip):
            raise BrowserError(
                f"'{host}' resolves to a non-public address ({ip})")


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


class BrowserWorker:
    """One worker subprocess. Speaks JSON lines over stdin/stdout.

    A reader thread puts reply lines on a queue, so a reply can be
    waited on with a timeout (a plain blocking read has none, and
    ``select`` does not work on pipes on Windows).
    """

    def __init__(self, settings: Settings):
        self.settings = settings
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
        with contextlib.suppress(OSError, ValueError):
            for line in self.proc.stdout:
                self._replies.put(line)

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
            env = dict(os.environ)
            env["PYTHONPATH"] = backend_dir + os.pathsep + env.get("PYTHONPATH", "")
            self.settings.data_dir.mkdir(parents=True, exist_ok=True)
            # Opened with a context manager: Popen duplicates the
            # handle into the child, so the parent copy may close
            # as soon as the worker is spawned — the child keeps
            # writing to the log through its own duplicate.
            with open(
                self.settings.data_dir / "browser-worker.log", "ab"
            ) as log_file:
                self.proc = subprocess.Popen(
                    [sys.executable, "-m", "ora_dot.browser_worker"],
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=log_file,
                    env=env,
                    cwd=str(self.settings.workdir),
                    text=True,
                    bufsize=1,
                    # No visible console: the worker is a long-lived
                    # background process — without this its console
                    # window would sit on the user's desktop the whole
                    # time Dot runs.
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
            self._replies = queue.Queue()
            self._reader = threading.Thread(
                target=self._reader_loop, daemon=True)
            self._reader.start()
            try:
                reply = self._send_locked(
                    {
                        "cmd": "start",
                        "profile_dir": str(self.settings.browser_profile_dir),
                        "proxy": _proxy_config(),
                        "ignore_https_errors": _ignore_https_errors(),
                        "headed": bool(headed) if headed is not None else False,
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

    def _send_locked(self, payload: dict, timeout: int) -> dict:
        if not self.running:
            raise BrowserError("browser worker is not running")
        self.proc.stdin.write(json.dumps(payload) + "\n")
        self.proc.stdin.flush()
        try:
            line = self._replies.get(timeout=timeout)
        except queue.Empty:
            raise BrowserError(
                "browser worker did not answer in time") from None
        if not line:
            raise BrowserError("browser worker closed its output")
        try:
            return json.loads(line)
        except ValueError:
            raise BrowserError("browser worker sent a bad reply") from None

    def send(self, payload: dict, timeout: int | None = None) -> dict:
        """Send one command, return the reply. A dead worker is
        restarted once; if the command then still fails, the caller
        sees the failure and the worker is left stopped."""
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
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=5)
            except (OSError, subprocess.TimeoutExpired):
                # Fall back to kill.
                with contextlib.suppress(OSError):
                    proc.kill()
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
        return self.send({"cmd": "open", "url": url})

    def read(self) -> dict:
        return self.send({"cmd": "read"})

    def click(self, selector: str) -> dict:
        return self.send({"cmd": "click", "selector": selector})

    def describe(self, selector: str) -> dict:
        """Read one element's tag / text / aria-label + page url/title
        without acting on it (P0: approval-card enrichment)."""
        return self.send({"cmd": "describe", "selector": selector})

    def fill(self, selector: str, value: str, allow_credentials: bool) -> dict:
        return self.send({"cmd": "fill", "selector": selector,
                          "value": value, "allow_credentials": allow_credentials})

    def download(self, url: str, downloads_dir: Path) -> dict:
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


_WORKER: BrowserWorker | None = None
_WORKER_LOCK = threading.Lock()


def get_worker(settings: Settings) -> BrowserWorker:
    """The app's one worker, started on first use."""
    global _WORKER
    with _WORKER_LOCK:
        if _WORKER is None:
            _WORKER = BrowserWorker(settings)
        if not _WORKER.running:
            _WORKER.start()
        return _WORKER


def ensure_headed(settings: Settings, headed: bool) -> dict:
    """Lane K (5.3, watchable browser): make the worker headed (a
    visible Chromium window the user can watch) or headless again.
    A running worker restarts when its mode must change — the open
    page is lost, and the reply says so. On a machine with no
    desktop (this Linux VM) a headed start fails, and the error is
    returned honestly."""
    global _WORKER
    with _WORKER_LOCK:
        if _WORKER is None:
            _WORKER = BrowserWorker(settings)
        was_running = _WORKER.running
        was_headed = _WORKER.headed
        try:
            _WORKER.start(headed=bool(headed))
        except BrowserError as e:
            return {"ok": False, "error": str(e),
                    "headed": was_headed if was_running else False}
        return {"ok": True, "headed": _WORKER.headed,
                "restarted": bool(was_running and was_headed != bool(headed)),
                "note": ("browser restarted — the open page was lost"
                         if was_running and was_headed != bool(headed)
                         else "browser is now visible"
                         if headed else "browser is headless again")}


def capture_page_screenshot(settings: Settings) -> dict:
    """Screenshot the open page via the active driver. The Playwright
    worker captures real pixels; the browser-use driver has no
    screenshot yet and says so (no fake image). Returns the worker
    reply with png_bytes decoded, or {ok: False, error}."""
    if _is_browser_use(settings):
        return {"ok": False,
                "error": "the browser-use driver cannot take screenshots yet — "
                         "switch the browser driver to playwright"}
    try:
        return get_worker(settings).screenshot()
    except BrowserError as e:
        return {"ok": False, "error": str(e)}


def close_worker() -> None:
    """Stop the app's worker (called on app shutdown)."""
    global _WORKER
    with _WORKER_LOCK:
        worker, _WORKER = _WORKER, None
    if worker is not None:
        worker.stop()
    close_browser_use_driver()


# --- driver switch ---------------------------------------------------------
# The browser tools run through ONE driver: the Playwright worker
# (default, ``ORA_DOT_BROWSER_DRIVER=playwright``) or the browser-use
# driver (``browser-use`` — local Chrome over CDP, Dot-authored cells
# only). Both expose the same five methods, so the tools, the gate,
# and the audit events do not change. The browser-use driver stays
# behind this switch until it proves out live on a real PC.

_BU_DRIVER = None
_BU_CONFIG: dict = {}


def configure_browser_use_driver(settings: Settings, allowed_domains=None,
                                 secrets=None, kind: str = "chromium",
                                 headless: bool = True) -> None:
    """Set the browser-use driver's config for the next run, stopping
    any driver that is running with an older config. ``secrets`` lives
    in memory only — it is never written to disk or the database."""
    close_browser_use_driver()
    _BU_CONFIG.clear()
    _BU_CONFIG.update({
        "settings": settings,
        "allowed_domains": list(allowed_domains or []),
        "secrets": dict(secrets or {}),
        "kind": kind,
        "headless": headless,
    })


def get_browser_use_driver(settings: Settings):
    """The browser-use driver singleton for this config."""
    global _BU_DRIVER
    with _WORKER_LOCK:
        if _BU_DRIVER is None:
            from .browser_use_driver import BrowserUseDriver

            cfg = _BU_CONFIG or {}
            _BU_DRIVER = BrowserUseDriver(
                cfg.get("settings", settings),
                allowed_domains=cfg.get("allowed_domains"),
                secrets=cfg.get("secrets"),
                kind=cfg.get("kind", "chromium"),
                headless=cfg.get("headless", True),
            )
        return _BU_DRIVER


def close_browser_use_driver() -> None:
    """Stop the browser-use driver, if one is running."""
    global _BU_DRIVER
    with _WORKER_LOCK:
        driver, _BU_DRIVER = _BU_DRIVER, None
    if driver is not None:
        driver.stop()


def get_driver(settings: Settings):
    """The active browser driver: Playwright worker by default,
    browser-use driver when the switch says so."""
    if str(getattr(settings, "browser_driver", "playwright")).lower() == "browser-use":
        return get_browser_use_driver(settings)
    return get_worker(settings)


def _is_browser_use(settings: Settings) -> bool:
    return str(getattr(settings, "browser_driver", "playwright")).lower() == "browser-use"


def _audit(db: Database, action: str, target: str, result: dict,
           timer: audit.Timer) -> None:
    """One browser audit event. The detail carries the outcome only —
    never page text, never a filled-in value.

    G6: suppressed inside a temporary chat — tools.run_tool sets the
    suppression flag when audit_events=False, so a temporary turn's
    browser actions leave no audit rows either.
    """
    if audit.audit_suppressed():
        return
    if result.get("ok"):
        detail = f"url={result.get('url', '')}"
        if result.get("title"):
            detail += f" title={result['title']!r}"
        if result.get("filename"):
            detail += (f" file={result['filename']} "
                       f"({result.get('bytes', 0)} bytes)")
    else:
        detail = f"error: {result.get('error', 'unknown error')}"
    audit.log_event(db, actor="ora-dot", kind="browser", action=action,
                    target=target[:500], detail=detail[:1000],
                    status="ok" if result.get("ok") else "failed",
                    duration_ms=timer.ms())


def open_page(db: Database, settings: Settings, url: str) -> dict:
    """Open a page in the active driver; returns title, url, text.

    Playwright: public URLs only (existing rule). browser-use: the
    driver enforces its own rules — public URLs, or the demo portal
    on loopback, inside the run's allowed domains."""
    timer = audit.Timer()
    try:
        if not _is_browser_use(settings):
            _validate_public_url(url)
        result = get_driver(settings).open(url)
    except BrowserError as e:
        result = {"ok": False, "error": str(e)}
    _audit(db, "open", url, result, timer)
    return result


def read_page(db: Database, settings: Settings) -> dict:
    """Read the text of the page currently open in the driver."""
    timer = audit.Timer()
    try:
        result = get_driver(settings).read()
    except BrowserError as e:
        result = {"ok": False, "error": str(e)}
    _audit(db, "read", result.get("url", ""), result, timer)
    return result


def click_element(db: Database, settings: Settings, selector: str) -> dict:
    """Click an element on the current page."""
    timer = audit.Timer()
    if not str(selector or "").strip():
        result = {"ok": False, "error": "selector is empty"}
    else:
        try:
            result = get_driver(settings).click(selector)
        except BrowserError as e:
            result = {"ok": False, "error": str(e)}
    _audit(db, "click", selector, result, timer)
    return result


def fill_field(db: Database, settings: Settings, selector: str,
               value: str, allow_credentials: bool = False) -> dict:
    """Fill a form field. Credential fields need ``allow_credentials``
    — the user must have explicitly asked for a login to be entered."""
    timer = audit.Timer()
    if not str(selector or "").strip():
        result = {"ok": False, "error": "selector is empty"}
    else:
        try:
            result = get_driver(settings).fill(
                selector, value, allow_credentials)
        except BrowserError as e:
            result = {"ok": False, "error": str(e)}
    _audit(db, "fill", selector, result, timer)
    return result


def download_file(db: Database, settings: Settings, url: str) -> dict:
    """Download a file into the app's downloads folder."""
    timer = audit.Timer()
    try:
        if not _is_browser_use(settings):
            _validate_public_url(url)
        settings.downloads_dir.mkdir(parents=True, exist_ok=True)
        result = get_driver(settings).download(url, settings.downloads_dir)
        if result.get("ok"):
            # Belt and braces: the file must really be inside the
            # downloads folder, whatever the driver reported.
            path = Path(str(result.get("path", "")))
            try:
                inside = path.resolve().is_relative_to(
                    settings.downloads_dir.resolve())
            except ValueError:
                inside = False
            if not inside or not path.is_file():
                result = {"ok": False,
                          "error": "download landed outside the "
                                   "downloads folder"}
    except BrowserError as e:
        result = {"ok": False, "error": str(e)}
    _audit(db, "download", url, result, timer)
    return result


def describe_element(settings: Settings, selector: str) -> dict | None:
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
        driver = get_driver(settings)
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


def current_page(settings: Settings) -> dict | None:
    """The open page's URL/title, if a browser is running — page
    context for a download approval. None when nothing is open."""
    try:
        status = browser_status(settings)
    except Exception:  # noqa: BLE001 — no page context is a fallback
        return None
    if not status.get("running") or not status.get("url"):
        return None
    return {"url": str(status.get("url") or ""),
            "title": str(status.get("title") or "")}


def close_browser(db: Database, settings: Settings) -> dict:
    """Close the active browser driver."""
    timer = audit.Timer()
    was_running = False
    if _is_browser_use(settings):
        was_running = _BU_DRIVER is not None and _BU_DRIVER.running
        close_browser_use_driver()
    else:
        was_running = _WORKER is not None and _WORKER.running
        close_worker()
    result = {"ok": True, "closed": bool(was_running),
              "note": "browser closed" if was_running
                      else "browser was not running"}
    _audit(db, "close", "", result, timer)
    return result


def browser_status(settings: Settings) -> dict:
    """Is the driver running, and what page is open? (Read-only.)
    ``headed`` says whether the browser window is visible to the
    user (lane K, 5.3)."""
    driver_name = "browser-use" if _is_browser_use(settings) else "playwright"
    if _is_browser_use(settings):
        driver = _BU_DRIVER
        if driver is None or not driver.running:
            return {"ok": True, "running": False, "url": None,
                    "title": None, "driver": driver_name, "headed": False,
                    "downloads_dir": str(settings.downloads_dir)}
        try:
            result = driver.status()
        except BrowserError as e:
            return {"ok": False, "running": False, "url": None,
                    "title": None, "error": str(e), "driver": driver_name,
                    "headed": False,
                    "downloads_dir": str(settings.downloads_dir)}
        result["driver"] = driver_name
        result["headed"] = False
        result["downloads_dir"] = str(settings.downloads_dir)
        return result
    if _WORKER is None or not _WORKER.running:
        return {"ok": True, "running": False, "url": None, "title": None,
                "driver": driver_name, "engine": "chromium",
                "headed": False,
                "downloads_dir": str(settings.downloads_dir)}
    try:
        result = _WORKER.status()
    except BrowserError as e:
        return {"ok": False, "running": False, "url": None, "title": None,
                "error": str(e), "driver": driver_name, "engine": "chromium",
                "headed": False,
                "downloads_dir": str(settings.downloads_dir)}
    result["driver"] = driver_name
    result["engine"] = str(result.get("engine") or "chromium")
    result["downloads_dir"] = str(settings.downloads_dir)
    return result
