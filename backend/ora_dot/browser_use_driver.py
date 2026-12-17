"""Browser-use driver — local Chrome over CDP, Dot-authored cells only.

Dot drives a real Chrome browser through the browser-use library
(``browser-use==1.0.6``, pinned), but Dot does NOT use browser-use's
``Agent``: that loop lets the model write arbitrary Python in a REPL
with raw CDP access, and there is no hook to pause before an action —
one cell could log in AND submit a payment before any gate sees it.
So Dot uses only browser-use's ``Browser`` (the local Chrome session)
and its ``Repl`` (the cell runner) as the driver. Dot's own loop picks
ONE action per turn from a fixed set, and Dot authors the REPL cell
itself from a fixed template below — the model never writes Python.

Local-first hardening (verified against the installed 1.0.6):
- Telemetry off: ``ANONYMIZED_TELEMETRY=false`` set before import.
  The update check is CLI-only and never runs for the Agent/driver.
- No cloud: the Browser is always local (kind 'chromium' launches a
  local Chromium, kind 'chrome' attaches to the user's open Chrome).
  No ``BROWSER_USE_API_KEY``, no web_search, no judge, no cloud
  browser. ``captcha_solver`` is a cloud-only option and is never
  passed for local browsers (passing it raises ValueError).
- ``allowed_domains`` is set per run: the REPL helpers refuse any
  other URL before navigating.
- Downloads land in the workspace downloads folder only, under a
  sanitised file name; the driver moves them into Dot's downloads
  folder and refuses anything that serves a web page.
- Credentials: a fill of a credential field types the value with
  ``type_secret(name)`` — the value is registered as a REPL secret
  for this run only, never appears in cell code, cell output, the
  audit log, or the database. Non-secret fills type with
  ``Input.insertText`` into the focused field.
- The REPL worker is NOT a sandbox (it runs as Dot's own process):
  that is exactly why only Dot-authored cells run in it.

The driver is synchronous on the outside (Dot's tool handlers are
sync) and runs browser-use's async API on a worker thread with its
own event loop. Every call is serialised with one lock.
"""

import asyncio
import contextlib
import json
import os
import re
import threading
import time
from pathlib import Path
from urllib.parse import urlparse

# Telemetry off, before browser_use is ever imported.
os.environ.setdefault("ANONYMIZED_TELEMETRY", "false")
os.environ.setdefault("BROWSER_USE_NO_UPDATE_CHECK", "1")

_TEXT_CAP = 6000
_CELL_TIMEOUT = 120.0
_DOWNLOAD_WAIT_SECONDS = 30.0

# A fill value that is a placeholder, not a real value: the driver
# resolves it from the run's in-memory secrets and types it with
# type_secret(). The placeholder (never the value) is what the model
# sees and what the approval record stores.
_SECRET_RE = re.compile(r"^<secret:([A-Za-z0-9_-]{1,64})>$")


def is_secret_placeholder(value: str) -> str | None:
    """The secret name when value is '<secret:name>', else None."""
    m = _SECRET_RE.match(str(value or "").strip())
    return m.group(1) if m else None


class BrowserUseError(Exception):
    """The browser-use driver failed, refused, or could not start."""


# --- Dot-authored REPL cells ---------------------------------------------
# Every cell is built here from fixed templates with JSON-encoded
# arguments. The model never writes a cell. A secret value never
# appears in a cell — credential fills use type_secret(name).


# Wait for the page to finish loading, with plain CDP only: `bu`
# exists ONLY in ultrafast mode (BU_MODE=ultrafast) — in the default
# mode the REPL has no `bu`, and bu.settle() raised NameError, killing
# every navigation cell before it read the page (found live, Nov 24).
# And a CDP evaluate issued while the page is mid-navigation can come
# back without a 'result' key at all — every read goes through _v(),
# which fails soft instead of raising KeyError (found live, Nov 24).
# Shape, verified live: browser-use's cdp() already unwraps one level,
# so an evaluate comes back as {'result': {'type': ..., 'value': ...}}
# — one 'result', not the raw two-level CDP shape.
_CDP_VAL = (
    "def _v(_r):\n"
    "    try:\n"
    "        return (_r or {}).get('result', {}).get('value')\n"
    "    except Exception:\n"
    "        return None\n"
)
_WAIT_READY = (
    "import time\n"
    + _CDP_VAL +
    "for _ in range(100):\n"
    "    if _v(cdp('Runtime.evaluate', expression='document.readyState', returnByValue=True)) == 'complete':\n"
    "        break\n"
    "    time.sleep(0.1)\n"
)
_EVAL_READ = (
    "r = cdp('Runtime.evaluate', expression='JSON.stringify({title: document.title, url: location.href, text: (document.body ? document.body.innerText : \"\").slice(0, 6000)})', returnByValue=True)\n"
    "print(_v(r) or '')\n"
)


def cell_open(url: str) -> str:
    return (
        "import json\n"
        f"cdp('Page.navigate', url={json.dumps(url)})\n"
        + _WAIT_READY +
        "r = cdp('Runtime.evaluate', expression='JSON.stringify({title: document.title, url: location.href, text: (document.body ? document.body.innerText : \"\").slice(0, 6000)})', returnByValue=True)\n"
        "print(_v(r) or '')\n"
    )


def cell_read() -> str:
    return (
        "import json\n"
        + _CDP_VAL +
        _EVAL_READ
    )


def cell_locate(selector: str) -> str:
    expr = (
        "(() => { const el = document.querySelector("
        + json.dumps(selector)
        + "); if (!el) return JSON.stringify({missing: true}); "
        "const b = el.getBoundingClientRect(); return JSON.stringify({"
        "x: b.x + b.width / 2, y: b.y + b.height / 2, "
        "text: ((el.innerText || el.value || '') + '').slice(0, 200), "
        "tag: el.tagName, type: el.getAttribute('type') || '', "
        "name: el.getAttribute('name') || '', "
        "id: el.getAttribute('id') || '', "
        "aria_label: el.getAttribute('aria-label') || '', "
        "href: el.getAttribute('href') || '', "
        "autocomplete: el.getAttribute('autocomplete') || ''}); })()"
    )
    return (
        "import json\n"
        + _CDP_VAL +
        f"r = cdp('Runtime.evaluate', expression={json.dumps(expr)}, returnByValue=True)\n"
        "print(_v(r) or '')\n"
    )


def cell_click_at(x: float, y: float) -> str:
    # A click that submits a form starts navigating a beat AFTER the
    # mouse events — without a pause first, readyState is still
    # 'complete' on the OLD page and the wait breaks at once, so the
    # cell reports the old URL (found live, Nov 24: the move-date
    # click reported /list while the confirmation page loaded after).
    return (
        "import json\n"
        f"cdp('Input.dispatchMouseEvent', type='mousePressed', x={x!r}, y={y!r}, button='left', clickCount=1)\n"
        f"cdp('Input.dispatchMouseEvent', type='mouseReleased', x={x!r}, y={y!r}, button='left', clickCount=1)\n"
        "import time\n"
        "time.sleep(0.5)\n"
        + _WAIT_READY +
        "r = cdp('Runtime.evaluate', expression='JSON.stringify({title: document.title, url: location.href})', returnByValue=True)\n"
        "print(_v(r) or '')\n"
    )


def cell_focus(selector: str) -> str:
    expr = (
        "(() => { const el = document.querySelector("
        + json.dumps(selector)
        + "); if (!el) return 'missing'; el.focus(); return 'ok'; })()"
    )
    return (
        "import json\n"
        + _CDP_VAL +
        f"r = cdp('Runtime.evaluate', expression={json.dumps(expr)}, returnByValue=True)\n"
        "print(_v(r) or '')\n"
    )


def cell_type_text(value: str) -> str:
    return f"cdp('Input.insertText', text={json.dumps(value)})\n"


def cell_type_secret(name: str) -> str:
    return f"type_secret({json.dumps(name)})\n"


def cell_navigate(url: str) -> str:
    """Navigate only — for downloads, where the page text must not be
    read (a file URL has no page to read)."""
    return (
        f"cdp('Page.navigate', url={json.dumps(url)})\n"
        + _WAIT_READY +
        "print('ok')\n"
    )


def cell_download_check() -> str:
    return (
        "import json\n"
        + _CDP_VAL +
        "r = cdp('Runtime.evaluate', expression='JSON.stringify({contentType: document.contentType, title: document.title, url: location.href})', returnByValue=True)\n"
        "print(_v(r) or '')\n"
    )


def _parse_cell_json(output: str) -> dict:
    """The JSON string a cell printed, or {} when it printed nothing usable."""
    text = (output or "").strip()
    if not text:
        return {}
    try:
        data = json.loads(text)
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


class BrowserUseDriver:
    """One browser-use Browser + Repl, driven synchronously.

    ``allowed_domains`` limits where the browser may navigate (the
    REPL helpers refuse the rest). ``secrets`` maps a secret name to
    its value for this run only — kept in memory, never written down.
    """

    def __init__(self, settings, allowed_domains=None, secrets=None,
                 kind: str = "chromium", headless: bool = True,
                 bot_id: str = "main"):
        self.settings = settings
        # Phase 5: this bot's own profile + workspace. Main keeps
        # the legacy paths; other bots are fully separate, so
        # cookies/logins/cells never cross between bots.
        from . import browser as _browser

        self.bot_id = _browser.resolve_bot_id(bot_id)
        if self.bot_id == "main":
            self.profile_dir = settings.data_dir / "browser-use-profile"
            self.workspace_dir = settings.browser_use_workspace
        else:
            safe = _browser._safe_bot_id(self.bot_id)
            self.profile_dir = (settings.data_dir
                                / "browser-use-profiles" / safe)
            self.workspace_dir = (settings.data_dir
                                  / "browser-use-workspaces" / safe)
        self.allowed_domains = list(allowed_domains or [])
        self.secrets = dict(secrets or {})
        self.kind = kind
        self.headless = headless
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        # RLock, not Lock: the public methods (open/read/click/fill/
        # download/close) take the lock and then call start()/stop(),
        # which take it again. A plain Lock deadlocks on the first
        # call — every driver call would hang forever. Found by the
        # live proof (Nov 24): open_page never returned.
        self._lock = threading.RLock()
        self._browser = None
        self._repl = None
        self._url: str | None = None
        self._title: str | None = None
        self._started = False
        self._env: dict | None = None

    def set_secrets(self, secrets: dict) -> None:
        """Replace the run's secrets (user-typed at approval time) and
        restart only the REPL with them — the browser and its tabs stay
        up. The values live in memory only."""
        with self._lock:
            self.secrets = dict(secrets or {})
            if not self._started or self._repl is None:
                return
            self._run(self._restart_repl_async(), timeout=60.0)

    async def _restart_repl_async(self) -> None:
        from browser_use.repl.session import Repl

        if self._repl is not None:
            # Shutdown must not crash: close() kills the worker
            # process tree (OSError) and waits on its exit
            # (TimeoutError); anything else it raises is a
            # RuntimeError from its own teardown.
            with contextlib.suppress(OSError, RuntimeError, TimeoutError):
                await self._repl.close()
        repl = Repl(
            self.workspace_dir,
            self._env,
            mode="default",
            secrets=self.secrets or None,
            reattach=self._browser.reattach if self._browser else None,
            after_cell=self._browser.after_cell if self._browser and self._browser.domains else None,
            highlight_actions=False,
        )
        await repl.start()
        self._repl = repl

    # -- lifecycle ---------------------------------------------------------

    @property
    def running(self) -> bool:
        return self._started and self._browser is not None

    def _ensure_loop(self) -> None:
        if self._loop is not None:
            return
        loop = asyncio.new_event_loop()
        self._loop = loop
        self._thread = threading.Thread(target=loop.run_forever, daemon=True)
        self._thread.start()

    def _run(self, coro, timeout: float = _CELL_TIMEOUT):
        self._ensure_loop()
        fut = asyncio.run_coroutine_threadsafe(coro, self._loop)
        return fut.result(timeout=timeout)

    def start(self) -> None:
        """Start the browser and the REPL. No-op when already running."""
        with self._lock:
            if self._started:
                return
            self._run(self._start_async(), timeout=120.0)
            self._started = True

    async def _start_async(self) -> None:
        from browser_use import Browser
        from browser_use.repl.session import Repl

        workspace = self.workspace_dir
        workspace.mkdir(parents=True, exist_ok=True)
        (workspace / "downloads").mkdir(parents=True, exist_ok=True)
        kwargs: dict = {"headless": self.headless}
        if getattr(self.settings, "browser_executable", ""):
            kwargs["executable_path"] = self.settings.browser_executable
        if self.kind == "chrome":
            browser = Browser(kind="chrome", **kwargs)
        else:
            browser = Browser(
                kind="chromium",
                user_data_dir=str(self.profile_dir),
                allowed_domains=self.allowed_domains or None,
                **kwargs,
            )
        # Downloads must land in the workspace, not the user's real
        # ~/Downloads: only the Agent sets this (agent/service.py),
        # and Dot does not use Agent — so set it here, before start()
        # (Browser._start_locked sends it to Chrome via
        # Browser.setDownloadBehavior). Found live, Nov 24: without
        # it the demo PDF went to ~/Downloads and the driver waited
        # 30 s for a file that would never arrive.
        browser._downloads_dir = workspace / "downloads"
        env = await browser.start()
        repl = Repl(
            workspace,
            env,
            mode="default",
            secrets=self.secrets or None,
            reattach=browser.reattach,
            after_cell=browser.after_cell if browser.domains else None,
            highlight_actions=False,
        )
        await repl.start()
        self._browser = browser
        self._repl = repl
        self._env = env

    def stop(self) -> None:
        with self._lock:
            if not self._started:
                return
            # Stop must not raise: _run can time out
            # (TimeoutError) or find its loop closed (RuntimeError),
            # and _stop_async's own shutdown suppresses the rest.
            with contextlib.suppress(OSError, RuntimeError, TimeoutError):
                self._run(self._stop_async(), timeout=30.0)
            self._browser = None
            self._repl = None
            self._started = False

    async def _stop_async(self) -> None:
        if self._repl is not None:
            # Shutdown must not crash (see _restart_repl_async).
            with contextlib.suppress(OSError, RuntimeError, TimeoutError):
                await self._repl.close()
        if self._browser is not None:
            # Browser.stop() closes the Playwright browser, which
            # raises playwright's Error when the browser is already
            # gone; imported lazily like Browser itself.
            from playwright.async_api import Error as _PlaywrightError

            with contextlib.suppress(
                    OSError, RuntimeError, TimeoutError, _PlaywrightError):
                await self._browser.stop()

    # -- URL rules ---------------------------------------------------------

    def _check_url(self, url: str) -> str:
        """Only http(s). Loopback only for the demo portal, and only
        its exact normalized URL
        ``http://127.0.0.1:<port>/demo/invoices`` — no subpaths, no
        query, no other spelling of the host (localhost, ::1,
        2130706433, 0x7f000001, ...). Anything else must be a public
        URL. Returns the canonical URL, which is the form that must
        navigate. Raises BrowserUseError otherwise.

        Fix Pack v2 Fix1: the old check was ``url.startswith(demo)``,
        so ``/demo/invoices/../../api/health`` (and its %2e / backslash
        spellings) passed the prefix and the browser resolved it to
        Dot's own API — an SSRF hole. Canonicalize first (percent-
        decode, backslash, lowercase scheme/host, dot-segment
        resolve, numeric-IP fold), then compare exactly."""
        import ipaddress

        from .browser import (
            BrowserError,
            _canonicalize_url,
            _is_blocked_address,
            _validate_public_url,
        )

        try:
            canonical = _canonicalize_url(url)
        except BrowserError as e:
            raise BrowserUseError(str(e)) from None
        demo = self.settings.demo_base_url
        # Exact demo: canonical form matches AND the spelling is the
        # literal host/path (scheme case aside). A numeric or encoded
        # spelling that merely canonicalizes to the demo is refused.
        literal_demo = re.compile(
            r"(?i:http)://127\.0\.0\.1:"
            + str(self.settings.port)
            + r"/demo/invoices")
        if canonical == demo and literal_demo.fullmatch(
                str(url or "").strip()):
            return canonical
        host = (urlparse(canonical).hostname or "").lower()
        literal_ip = None
        try:
            literal_ip = ipaddress.ip_address(host)
        except ValueError:
            pass
        if (host == "localhost" or host.endswith(".localhost")
                or (literal_ip is not None
                    and _is_blocked_address(literal_ip))):
            raise BrowserUseError(
                "loopback/private URLs are not allowed here — only "
                "the exact demo portal URL may be opened on this "
                "machine")
        try:
            canonical = _validate_public_url(canonical)
        except BrowserError as e:
            raise BrowserUseError(str(e)) from None
        if self.allowed_domains:
            from browser_use.repl.session import domain_matches

            if not any(domain_matches(canonical, pat)
                       for pat in self.allowed_domains):
                raise BrowserUseError(
                    f"'{host}' is not in this run's allowed domains")
        return canonical

    # -- cells -------------------------------------------------------------

    def _exec(self, code: str, timeout: float = _CELL_TIMEOUT) -> dict:
        """Run one Dot-authored cell. Returns the parsed JSON the cell
        printed, or {'ok': False, 'error': ...} when the cell failed."""
        if not self._started or self._repl is None:
            raise BrowserUseError("browser-use driver is not started")
        result = self._run(self._repl.call("exec", code, timeout),
                           timeout=timeout + 30.0)
        if result.get("error"):
            return {"ok": False, "error": str(result["error"])[:500]}
        return _parse_cell_json(result.get("output") or "")

    def _note_page(self, info: dict) -> None:
        if info.get("url"):
            self._url = info["url"]
        if info.get("title"):
            self._title = info["title"]

    # -- the five primitives ------------------------------------------------

    def open(self, url: str) -> dict:
        with self._lock:
            try:
                url = self._check_url(url)
                self.start()
                info = self._exec(cell_open(url))
            except BrowserUseError as e:
                return {"ok": False, "error": str(e)}
            except Exception as e:  # noqa: BLE001 — a driver error is data
                return {"ok": False, "error": str(e)[:500]}
            if not info.get("url"):
                return {"ok": False, "error": "the page did not answer"}
            self._note_page(info)
            text = str(info.get("text", ""))[:_TEXT_CAP]
            return {"ok": True, "title": info.get("title", ""),
                    "url": info["url"], "text": text}

    def read(self) -> dict:
        with self._lock:
            try:
                self.start()
                info = self._exec(cell_read())
            except BrowserUseError as e:
                return {"ok": False, "error": str(e)}
            except Exception as e:  # noqa: BLE001 — a driver error is data
                return {"ok": False, "error": str(e)[:500]}
            if not info.get("url"):
                return {"ok": False, "error": "no page is open"}
            self._note_page(info)
            text = str(info.get("text", ""))[:_TEXT_CAP]
            return {"ok": True, "title": info.get("title", ""),
                    "url": info["url"], "text": text}

    def describe(self, selector: str) -> dict:
        """Read one element's tag / text / aria-label + page url/title
        without acting on it (P0: approval-card enrichment). The
        browser-use driver CAN supply every field: cell_locate
        returns tag, text, type, name, id, aria-label and href, and
        the driver tracks the current url/title itself."""
        with self._lock:
            try:
                self.start()
                found = self._exec(cell_locate(selector))
            except BrowserUseError as e:
                return {"ok": False, "error": str(e)}
            except Exception as e:  # noqa: BLE001 — a driver error is data
                return {"ok": False, "error": str(e)[:500]}
            if found.get("missing"):
                return {"ok": False,
                        "error": f"no element matches '{selector}'"}
            return {"ok": True,
                    "element": {
                        "tag": str(found.get("tag", "")),
                        "text": str(found.get("text", "")),
                        "aria_label": str(found.get("aria_label", "")),
                        "href": str(found.get("href", "")),
                        "type": str(found.get("type", "")),
                        "name": str(found.get("name", "")),
                        "id": str(found.get("id", "")),
                    },
                    "url": self._url or "", "title": self._title or ""}

    def click(self, selector: str) -> dict:
        with self._lock:
            try:
                self.start()
                found = self._exec(cell_locate(selector))
            except BrowserUseError as e:
                return {"ok": False, "error": str(e)}
            except Exception as e:  # noqa: BLE001 — a driver error is data
                return {"ok": False, "error": str(e)[:500]}
            if found.get("missing"):
                return {"ok": False,
                        "error": f"no element matches '{selector}'"}
            from .browser_worker import is_purchase_target

            if is_purchase_target(str(found.get("text", ""))):
                return {"ok": False,
                        "error": "purchase actions are not allowed "
                                 "through the browser"}
            try:
                info = self._exec(cell_click_at(float(found["x"]),
                                                float(found["y"])))
            except Exception as e:  # noqa: BLE001 — a driver error is data
                return {"ok": False, "error": str(e)[:500]}
            if not info.get("url"):
                return {"ok": False, "error": "the click did not answer"}
            self._note_page(info)
            return {"ok": True, "url": info["url"],
                    "title": info.get("title", ""),
                    "element": {
                        "tag": str(found.get("tag", "")),
                        "text": str(found.get("text", "")),
                        "aria_label": str(found.get("aria_label", "")),
                        "href": str(found.get("href", ""))}}

    def fill(self, selector: str, value: str,
             allow_credentials: bool = False) -> dict:
        with self._lock:
            try:
                self.start()
                found = self._exec(cell_locate(selector))
            except BrowserUseError as e:
                return {"ok": False, "error": str(e)}
            except Exception as e:  # noqa: BLE001 — a driver error is data
                return {"ok": False, "error": str(e)[:500]}
            if found.get("missing"):
                return {"ok": False,
                        "error": f"no element matches '{selector}'"}
            from .browser_worker import is_credential_field

            secret_name = is_secret_placeholder(value)
            if is_credential_field(
                str(found.get("type", "")),
                str(found.get("name", "")),
                str(found.get("id", "")),
                str(found.get("autocomplete", "")),
            ):
                if not allow_credentials:
                    return {"ok": False,
                            "error": "this field looks like a login or "
                                     "one-time-code field — the user must "
                                     "explicitly ask for credentials to "
                                     "be entered"}
                if secret_name is not None and secret_name not in self.secrets:
                    return {"ok": False,
                            "error": f"no secret named '{secret_name}' was "
                                     "provided for this run"}
            try:
                focused = self._exec(cell_focus(selector))
                if focused.get("missing"):
                    return {"ok": False,
                            "error": f"no element matches '{selector}'"}
                if secret_name is not None:
                    typed = self._exec(cell_type_secret(secret_name))
                else:
                    typed = self._exec(cell_type_text(value))
            except Exception as e:  # noqa: BLE001 — a driver error is data
                return {"ok": False, "error": str(e)[:500]}
            if typed.get("ok") is False:
                return typed
            return {"ok": True, "url": self._url or "",
                    "element": {
                        "tag": str(found.get("tag", "")),
                        "text": str(found.get("text", "")),
                        "aria_label": str(found.get("aria_label", "")),
                        "href": str(found.get("href", ""))}}

    def download(self, url: str, downloads_dir: Path) -> dict:
        with self._lock:
            try:
                url = self._check_url(url)
                self.start()
                before = {
                    p.name for p in
                    (self.workspace_dir / "downloads").iterdir()
                } if (self.workspace_dir / "downloads").is_dir() else set()
                self._exec(cell_navigate(url))
                info = self._exec(cell_download_check())
            except BrowserUseError as e:
                return {"ok": False, "error": str(e)}
            except Exception as e:  # noqa: BLE001 — a driver error is data
                return {"ok": False, "error": str(e)[:500]}
            # A file served as an attachment never navigates the tab:
            # Chrome downloads it in the background and the tab stays
            # on the previous page (whose contentType is text/html).
            # Only refuse when the tab actually landed on the URL and
            # that page is HTML. Found live, Nov 24: the demo PDF was
            # refused because the check read the list page's type.
            if (str(info.get("url", "")) == url
                    and str(info.get("contentType", "")) == "text/html"):
                return {"ok": False,
                        "error": "this URL serves a web page, not a file"}
            target = self._wait_for_download(before)
            if target is None:
                return {"ok": False,
                        "error": "the download did not arrive"}
            from .browser_worker import safe_filename

            downloads_dir.mkdir(parents=True, exist_ok=True)
            dest = downloads_dir / safe_filename(target.name)
            try:
                dest.write_bytes(target.read_bytes())
                target.unlink()
            except OSError as e:
                return {"ok": False, "error": f"could not save download: {e}"}
            return {"ok": True, "path": str(dest), "filename": dest.name,
                    "bytes": dest.stat().st_size}

    def _wait_for_download(self, before: set) -> Path | None:
        """The file that appeared in the workspace downloads folder
        (a download Chrome finished), or None on timeout."""
        folder = self.workspace_dir / "downloads"
        deadline = time.monotonic() + _DOWNLOAD_WAIT_SECONDS
        while time.monotonic() < deadline:
            try:
                now = {p for p in folder.iterdir() if p.is_file()}
            except OSError:
                now = set()
            fresh = [p for p in now
                     if p.name not in before
                     and not p.name.endswith((".crdownload", ".tmp"))]
            if fresh:
                fresh.sort(key=lambda p: p.stat().st_mtime, reverse=True)
                return fresh[0]
            time.sleep(0.5)
        return None

    def status(self) -> dict:
        if not self._started:
            return {"ok": True, "running": False, "url": None, "title": None}
        return {"ok": True, "running": True, "url": self._url,
                "title": self._title}
