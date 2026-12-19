"""Browser worker — the isolated process that drives a real browser.

ORA dot talks to this worker, never to Playwright directly. The worker
is a separate process (started by ``browser.py``) with its own Chromium
profile under the app's data dir. It reads one JSON command per line on
stdin and writes one JSON result per line on stdout; diagnostics go to
stderr only, so stdout stays clean JSON.

Commands: start, open, read, describe, click, fill, download, status, close.
``describe`` reads one element's tag / visible text / aria-label
without acting on it — the approval gate uses it so the card names
the real element instead of a raw CSS selector. ``screenshot``
captures the open page as PNG (lane K, 4.5). Every open / read /
click / fill reply also carries ``wall`` — a detected CAPTCHA or
login wall, or None (lane K, 5.4): the agent loop stops honestly on
a wall instead of claiming it got through. ``start`` takes
``headed``: a visible Chromium window so the user can watch Dot
work (lane K, 5.3); headless stays the default.

Bounds (Phase 4 — the worker enforces them where the page is visible):
- A field that looks like a login / one-time-code field is NOT filled
  unless ``allow_credentials`` is true — the user must have explicitly
  asked for credentials to be entered.
- An element that looks like a purchase / checkout control is NOT
  clicked — no purchases through the browser in Phase 4.
- Downloads are saved only inside the downloads folder given by the
  parent, under a sanitised file name (no path traversal).

The guard predicates (``is_credential_field``, ``is_purchase_target``)
and ``safe_filename`` are pure functions so the unit tests can check
them without launching a browser.
"""

import base64
import contextlib
import hashlib
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from . import page_truth as _truth
from . import snapshot as _snap_mod
from .wall_detection import detect_wall

# Obscura browser engine (opt-in, Chromium stays the default).
#
# Obscura is an open-source headless browser in Rust
# (h4ckf0r0day/obscura, Apache-2.0). The worker drives it through
# its Chrome DevTools Protocol server: ``obscura serve`` plus
# Playwright's ``connect_over_cdp``. No Chrome/Node is needed and a
# Windows x86_64 zip ships, so the same engine runs on Teji's PC
# (binary on PATH, or ORA_DOT_OBSCURA_PATH).
#
# The release is pinned, not "latest": the worker checks
# ``obscura --version`` AND the extracted binary's sha256 at every
# start, and any mismatch falls back to Chromium. The sha256 values
# below are the extracted binaries from the release archives whose
# digests were verified at pin time:
#   Linux x86_64 tar.gz:
#     f651a7f478affbc386d2b1a64b8583893b7d81760fb00de7b1ce75a7f8c244ec
#   Windows x86_64 zip:
#     467bce9ce8b3c8dbc5759b0da3aa22737b6d2ceba50c819bb602093768a54417
OBSCURA_VERSION = "0.2.8"
OBSCURA_RELEASE_TAG = "v0.2.8"
OBSCURA_BINARY_SHA256 = {
    "linux-x86_64":
        "5d12335cce2dcee0d70c890210108f71d1ff283fd6698f772d3a796bc448807c",
    "windows-x86_64":
        "f9ce0cc50444b22e68beed1c2b9721efbcfe77a872e31dfd26eddea545695b8f",
}
OBSCURA_START_TIMEOUT_S = 30.0


class ObscuraError(Exception):
    """The Obscura binary is missing, wrong, or would not start."""


def _obscura_platform_key() -> str | None:
    """'linux-x86_64' / 'windows-x86_64' when the extracted binary
    hash is pinned for this platform, else None (version check only)."""
    import platform

    machine = platform.machine().lower()
    if machine in ("x86_64", "amd64"):
        if sys.platform.startswith("linux"):
            return "linux-x86_64"
        if sys.platform.startswith("win"):
            return "windows-x86_64"
    return None


def _resolve_obscura_binary(obscura_path: str) -> str:
    """Absolute path of a usable `obscura` binary, or raise."""
    candidate = (obscura_path or "").strip()
    if candidate:
        found = candidate
        if not (os.path.isfile(found) and os.access(found, os.X_OK)):
            raise ObscuraError(f"obscura binary not found: {found}")
        return os.path.abspath(found)
    on_path = shutil.which("obscura")
    if not on_path:
        raise ObscuraError("obscura binary not found on PATH")
    return on_path


def _check_obscura_version(binary: str) -> str:
    """Run `obscura --version`; return the version, or raise unless
    it is exactly the pinned one."""
    try:
        proc = subprocess.run(
            [binary, "--version"], capture_output=True, text=True,
            timeout=15, check=False,
            # No visible console window on the user's desktop.
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.TimeoutExpired) as e:
        raise ObscuraError(f"obscura --version failed: {e}") from e
    out = (proc.stdout or "") + (proc.stderr or "")
    match = re.search(r"obscura\s+([0-9]+\.[0-9]+\.[0-9]+)", out)
    if not match:
        raise ObscuraError("obscura --version did not report a version")
    version = match.group(1)
    if version != OBSCURA_VERSION:
        raise ObscuraError(
            f"obscura version {version} is not the pinned "
            f"{OBSCURA_VERSION}"
        )
    return version


def _verify_obscura_binary_hash(binary: str, expected: str) -> None:
    """sha256 of the binary must match the pinned value, or raise."""
    digest = hashlib.sha256()
    with open(binary, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    actual = digest.hexdigest()
    if actual != expected:
        raise ObscuraError(
            "obscura binary checksum mismatch "
            f"(expected {expected[:16]}..., got {actual[:16]}...)"
        )


def _free_local_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _start_obscura(pw, profile_dir: str, obscura_path: str):
    """Start `obscura serve` and connect Playwright over CDP.

    Returns (context, page, proc). Raises ObscuraError on any
    failure; the caller falls back to Chromium. Obscura is headless
    only — a headed request is a caller error, never passed through.
    The binary is resolved, version-checked, and (on pinned
    platforms) checksum-checked before it is launched.
    """
    binary = _resolve_obscura_binary(obscura_path)
    _check_obscura_version(binary)
    platform_key = _obscura_platform_key()
    if platform_key is not None:
        _verify_obscura_binary_hash(binary, OBSCURA_BINARY_SHA256[platform_key])
    port = _free_local_port()
    ready_fd, ready_path = tempfile.mkstemp(prefix="obscura-ready-")
    os.close(ready_fd)
    storage_dir = str(Path(profile_dir or ".") / "obscura")
    proc = subprocess.Popen(
        [binary, "serve", "--port", str(port), "--host", "127.0.0.1",
         "--storage-dir", storage_dir, "--ready-file", ready_path,
         "--quiet"],
        stdout=subprocess.DEVNULL, stderr=sys.stderr,
        # No visible console: obscura is a headless background
        # server — its console must not sit on the user's desktop.
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    try:
        deadline = time.monotonic() + OBSCURA_START_TIMEOUT_S
        bound_port = None
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                raise ObscuraError(
                    f"obscura serve exited early (code {proc.returncode})"
                )
            try:
                with open(ready_path, "r", encoding="utf-8") as fh:
                    ready = json.load(fh)
                bound_port = int(ready.get("port") or port)
                break
            except (OSError, ValueError, TypeError):
                time.sleep(0.1)
        if bound_port is None:
            raise ObscuraError("obscura serve did not become ready in time")
        # The browser talks CDP over a websocket on loopback only.
        # Proxy settings come from the process environment — Obscura
        # reads https_proxy itself — so no proxy is passed here and
        # no credential ever appears in the command line.
        browser = pw.chromium.connect_over_cdp(
            f"ws://127.0.0.1:{bound_port}", timeout=15000
        )
        context = browser.new_context(viewport={"width": 1280, "height": 720})
        page = context.new_page()
        return context, page, proc
    except Exception:
        with contextlib.suppress(Exception):
            proc.terminate()
            proc.wait(timeout=5)
        raise
    finally:
        with contextlib.suppress(OSError):
            os.unlink(ready_path)


def _start_chromium(pw, profile_dir: str, proxy, ignore_https_errors: bool,
                    headed: bool):
    """The existing Chromium start, unchanged in behaviour."""
    context = pw.chromium.launch_persistent_context(
        profile_dir,
        headless=not headed,
        # Headed: real window size so the user can read the page
        # and finish a login/2FA in it, not a tiny fixed viewport.
        viewport=None if headed else {"width": 1280, "height": 800},
        args=["--no-sandbox", "--disable-dev-shm-usage"]
        + (["--start-maximized"] if headed else []),
        proxy=proxy,
        ignore_https_errors=ignore_https_errors,
    )
    page = _initial_page(context)
    return context, page

_TEXT_CAP = 6000

_CREDENTIAL_TOKENS = {"password", "passwd", "pwd", "passcode", "otp", "pin", "secret"}
_CREDENTIAL_AUTOCOMPLETE = {"current-password", "new-password", "one-time-code"}

_PURCHASE_PHRASES = (
    "buy now", "buy", "add to cart", "add to basket", "checkout",
    "check out", "place order", "complete order", "pay now",
    "confirm purchase", "proceed to payment", "complete purchase",
)


def _field_tokens(*values: str) -> set:
    tokens = set()
    for value in values:
        if not value:
            continue
        for tok in re.split(r"[^a-z0-9]+", str(value).lower()):
            if tok:
                tokens.add(tok)
    return tokens


def is_credential_field(
    field_type: str = "", name: str = "", element_id: str = "",
    autocomplete: str = "",
) -> bool:
    """True when a form field looks like a login / one-time-code field."""
    if (field_type or "").strip().lower() == "password":
        return True
    if (autocomplete or "").strip().lower() in _CREDENTIAL_AUTOCOMPLETE:
        return True
    return bool(_field_tokens(name, element_id) & _CREDENTIAL_TOKENS)


def is_purchase_target(text: str = "", aria_label: str = "", href: str = "") -> bool:
    """True when an element looks like a purchase / checkout control."""
    hay = f"{text} {aria_label} {href}".lower()
    return any(
        re.search(rf"\b{re.escape(phrase)}\b", hay)
        for phrase in _PURCHASE_PHRASES
    )


def safe_filename(name: str) -> str:
    """A file name that cannot escape its folder: base name only, only
    safe characters, never empty, never '.' or '..'."""
    base = Path(str(name or "")).name.strip()
    base = re.sub(r"[^A-Za-z0-9._-]+", "_", base)
    base = base.strip("._") or "download"
    return base[:200]


def _filename_from_headers(headers: dict) -> str | None:
    """File name from a Content-Disposition header, if the server sent one."""
    cd = headers.get("content-disposition") or headers.get("Content-Disposition")
    if not cd:
        return None
    try:
        from email.message import Message

        msg = Message()
        msg["content-disposition"] = cd
        return msg.get_filename()
    except Exception:  # noqa: BLE001 — a bad header just means no name
        return None


# --- Phase 4: snapshot v2 ----------------------------------------------
# Runs inside the page. Numbers the visible interactive elements in page
# order and tags each with data-ora-ref="N" so a later action can find the
# same element again. Nothing is clicked or typed.
_SNAPSHOT_JS = r"""
(max) => {
  const clip = (s, n) => String(s || '').replace(/\s+/g, ' ').trim().slice(0, n);
  const roleOf = (el) => {
    const r = el.getAttribute('role');
    if (r) return r;
    const t = el.tagName.toLowerCase();
    if (t === 'a') return 'link';
    if (t === 'input') return 'input';
    return t;
  };
  const labelOf = (el) => clip(
    el.getAttribute('aria-label') || el.innerText || el.value ||
    el.getAttribute('placeholder') || el.getAttribute('title') ||
    el.getAttribute('alt') || el.getAttribute('name') || '', 80);
  const sigOf = (el) => roleOf(el) + '|' + labelOf(el);
  window.__oraSigOf = sigOf;
  document.querySelectorAll('[data-ora-ref]').forEach(
    e => e.removeAttribute('data-ora-ref'));
  const sel = 'a[href],button,input:not([type=hidden]),select,textarea,' +
    '[role=button],[role=link],[role=checkbox],[role=tab],[role=menuitem],' +
    '[contenteditable=true],[onclick]';
  const out = [];
  let n = 0;
  for (const el of document.querySelectorAll(sel)) {
    if (out.length >= max) break;
    const st = getComputedStyle(el);
    if (st.visibility === 'hidden' || st.display === 'none') continue;
    if (!el.getClientRects().length) continue;
    n += 1;
    el.setAttribute('data-ora-ref', String(n));
    out.push({n, role: roleOf(el), label: labelOf(el),
              href: el.getAttribute('href') || '',
              type: el.getAttribute('type') || '', sig: sigOf(el)});
  }
  return out;
}
"""

_REF_JS = r"""
(n) => {
  const el = document.querySelector('[data-ora-ref="' + n + '"]');
  if (!el) return null;
  const clip = (s, k) => String(s || '').replace(/\s+/g, ' ').trim().slice(0, k);
  return {sig: window.__oraSigOf ? window.__oraSigOf(el) : null,
          tag: el.tagName, text: clip(el.innerText, 200),
          aria_label: el.getAttribute('aria-label') || '',
          href: el.getAttribute('href') || ''};
}
"""

_SNAP_MAX_ELEMENTS = 1500
_snap_state: dict = {"counter": 0, "last": None}


# --- Phase 6: tabs, dialogs, readiness ------------------------------------
_tab_state: dict = {"known": set(), "watched": set(), "dialogs": [],
                    "refs": []}
_PAGE_CMDS = {"open", "read", "click", "fill", "snapshot", "ref",
              "describe", "screenshot", "wait", "status", "download"}
_NEW_TAB_WAIT_S = 3.0      # after clicking a target=_blank link
_QUICK_TAB_WAIT_S = 0.4    # after any other click
_SPA_WAIT_S = 4.0          # an empty page gets this long to render


def _watch(page) -> None:
    """Handle JavaScript pop-ups on this tab: an alert is accepted, any
    question is dismissed, and what happened is reported once."""
    if id(page) in _tab_state["watched"]:
        return
    _tab_state["watched"].add(id(page))

    def _on_dialog(dialog) -> None:
        kind, msg = dialog.type, dialog.message
        note = _truth.dialog_note(kind, msg)
        _tab_state["dialogs"].append(note)
        with contextlib.suppress(Exception):  # page already gone
            if note["handled"] == "accepted":
                dialog.accept()
            else:
                dialog.dismiss()

    page.on("dialog", _on_dialog)


def _resync(context, page):
    """(page, switched): follow a tab that opened since the last look,
    or recover when the current tab was closed."""
    with contextlib.suppress(Exception):
        page.wait_for_timeout(50)  # let pending browser events land
    chosen = _truth.pick_page(list(context.pages), page,
                              _tab_state["known"])
    for p in context.pages:
        if id(p) not in _tab_state["known"]:
            _tab_state["refs"].append(p)  # keep alive: ids must not recycle
        _tab_state["known"].add(id(p))
        if not p.is_closed():
            _watch(p)
    if chosen is None:
        chosen = context.new_page()
        _tab_state["known"].add(id(chosen))
        _watch(chosen)
    switched = chosen is not page
    if switched:
        with contextlib.suppress(Exception):
            chosen.wait_for_load_state("domcontentloaded", timeout=5000)
    return chosen, switched


def _await_new_tab(context, page, before: int, wait_s: float) -> None:
    """Give a click a moment to open a tab (they open asynchronously).
    Waits with the page's own timer: the sync Playwright API only
    delivers browser events while it is being called, so time.sleep
    would never see the new tab."""
    deadline = time.monotonic() + wait_s
    while time.monotonic() < deadline:
        if len(context.pages) > before:
            return
        page.wait_for_timeout(100)


def _ready_text(page) -> str:
    """Page text, waiting a little for a late-rendering page: only when
    the first read is empty, so normal pages are not slowed."""
    text = _page_text(page)
    if not _truth.is_empty_page(text):
        return text
    with contextlib.suppress(Exception):
        page.wait_for_load_state("networkidle", timeout=2500)
    deadline = time.monotonic() + _SPA_WAIT_S
    while time.monotonic() < deadline:
        text = _page_text(page)
        if not _truth.is_empty_page(text):
            break
        time.sleep(0.25)
    return text


def _truth_extras(switched: bool, text: str) -> dict:
    """The page-truth fields every page reply carries."""
    extra: dict = {"empty": _truth.is_empty_page(text)}
    if switched:
        extra["new_tab"] = True
    if _tab_state["dialogs"]:
        extra["dialogs"] = list(_tab_state["dialogs"])
        _tab_state["dialogs"].clear()
    if extra["empty"]:
        extra["note"] = ("The page has almost no readable text — it may "
                         "still be loading or need JavaScript. Do not "
                         "claim to have read it.")
    return extra


def _do_wait(page, cmd: dict) -> dict:
    """Wait for a selector to be visible (bounded) — found is False on
    a timeout, never an error."""
    selector = str(cmd.get("selector", ""))
    secs = min(15.0, max(1.0, float(cmd.get("timeout_s") or 5)))
    found = False
    if selector:
        try:
            page.wait_for_selector(selector, state="visible",
                                   timeout=int(secs * 1000))
            found = True
        except Exception:  # noqa: BLE001 — a timeout means not found
            found = False
    else:
        with contextlib.suppress(Exception):
            page.wait_for_load_state("networkidle",
                                     timeout=int(secs * 1000))
            found = True
    return {"ok": True, "found": found, "url": page.url,
            "title": page.title()}


def _do_snapshot(page, engine: str) -> dict:
    """Number the visible interactive elements and remember the numbering
    (id, url, signatures) so a later number can be checked for staleness."""
    found = page.evaluate(_SNAPSHOT_JS, _SNAP_MAX_ELEMENTS)
    _snap_state["counter"] += 1
    sid = f"s{_snap_state['counter']}"
    _snap_state["last"] = {
        "id": sid, "url": page.url,
        "refs": {int(e["n"]): e["sig"] for e in found}}
    for e in found:
        e.pop("sig", None)
    return {"ok": True, "snapshot_id": sid, "elements": found,
            "url": page.url, "title": page.title(), "engine": engine,
            "wall": _wall(page)}


def _do_ref(page, cmd: dict) -> dict:
    """Turn a snapshot number into a selector — or refuse it when the
    page changed since the snapshot."""
    n = cmd.get("n")
    try:
        live = page.evaluate(_REF_JS, n)
    except Exception:  # noqa: BLE001 — page mid-navigation
        live = None
    why = _snap_mod.check_ref(_snap_state["last"], n, cmd.get("snapshot_id"),
                              page.url, (live or {}).get("sig"))
    if why:
        return {"ok": False, "error": why,
                "stale": why == _snap_mod.STALE_MESSAGE}
    num = int(str(n))  # check_ref already proved it is a whole number
    return {"ok": True, "n": num,
            "selector": f'[data-ora-ref="{num}"]',
            "element": {k: (live or {}).get(k, "")
                        for k in ("tag", "text", "aria_label", "href")},
            "url": page.url, "title": page.title()}


def _page_text(page) -> str:
    try:
        text = page.inner_text("body", timeout=5000) or ""
    except Exception:  # noqa: BLE001 — some pages have no readable body
        text = ""
    if len(text) > _TEXT_CAP:
        text = text[:_TEXT_CAP] + f"\n...[truncated, {len(text)} chars total]"
    return text


def _front(page, headed: bool) -> None:
    """Bring the browser window to the front after an action, so the
    user sees what Dot just did. Only when there is a window (headed);
    a failure is NOT swallowed: it becomes the command's error reply,
    so the chat says so instead of acting on a window nobody can see."""
    if headed:
        page.bring_to_front()


def _page_title(page) -> str:
    return str(page.title())


def _settle(page) -> None:
    """After Enter in a field, give the navigation it may cause a
    moment to land, so the reply reads the NEW page. A page that never
    navigates (a plain input) just times out quietly."""
    from playwright.sync_api import Error as PlaywrightError
    with contextlib.suppress(PlaywrightError):
        page.wait_for_load_state("domcontentloaded", timeout=10000)


def _wall(page) -> dict | None:
    """A CAPTCHA / login wall on the current page, if any — from the
    same text the model sees. None on a normal page. Attached to
    every open/read/click/fill reply so the parent (and the agent
    loop) can stop honestly instead of claiming progress."""
    try:
        text = _page_text(page)
    except Exception:  # noqa: BLE001 — no text, no wall
        return None
    try:
        title = page.title() or ""
        url = page.url or ""
    except Exception:  # noqa: BLE001 — title/url unreadable
        title, url = "", ""
    return detect_wall(text, title, url)


def _initial_page(context):
    """The page to drive after launch. A persistent profile restores
    its previous tabs — adding new_page() on top left the user
    staring at two about:blank tabs (Dec 13 video). Reuse the first
    restored page and close extra blank tabs; only create a page
    when the context has none."""
    pages = list(getattr(context, "pages", None) or [])
    if not pages:
        return context.new_page()
    page = pages[0]
    for extra in pages[1:]:
        if (getattr(extra, "url", "") or "") in ("about:blank", ""):
            with contextlib.suppress(Exception):
                extra.close()
    return page


def _reply(obj: dict) -> None:
    sys.stdout.write(json.dumps(obj, default=str) + "\n")
    sys.stdout.flush()


def main() -> int:
    try:
        from playwright.sync_api import Error as PlaywrightError
        from playwright.sync_api import sync_playwright
    except ImportError as e:
        print(f"browser worker: playwright is not installed: {e}", file=sys.stderr)
        return 2

    # Playwright objects: None until the "start" command succeeds. They are
    # typed Any (playwright has no stubs here) so the command branches that
    # run after start do not need a None check at every call.
    context: Any = None
    page: Any = None
    pw = None
    headed = False
    engine = "chromium"
    obscura_proc = None
    try:
        for line in sys.stdin:
            line = line.strip()
            if not line:
                continue
            try:
                cmd = json.loads(line)
            except ValueError:
                _reply({"ok": False, "error": "bad JSON command"})
                continue
            name = cmd.get("cmd")
            try:
                switched = False
                if context is not None and name in _PAGE_CMDS:
                    page, switched = _resync(context, page)
                if name == "start":
                    if context is not None:
                        _reply({"ok": True, "started": True,
                                "engine": engine,
                                "note": "already running"})
                        continue
                    profile_dir = str(cmd.get("profile_dir", ""))
                    proxy = cmd.get("proxy") or None
                    ignore_https_errors = bool(cmd.get("ignore_https_errors"))
                    # Lane K (5.3, watchable browser): headed=True
                    # opens a real, visible Chromium window on the PC
                    # so the user can watch Dot work. Default stays
                    # headless — headed needs a desktop, and the VM
                    # has none (the launch then fails honestly).
                    headed = bool(cmd.get("headed"))
                    # Engine: "chromium" (default) or "obscura".
                    # Anything else is treated as chromium. Obscura
                    # is headless-only, so a headed request falls
                    # back to Chromium; any Obscura start/connect
                    # failure falls back too, and the reply says so.
                    wanted = str(cmd.get("engine") or "chromium").strip().lower()
                    obscura_path = str(cmd.get("obscura_path") or "")
                    pw = sync_playwright().start()
                    fallback_note = None
                    if wanted == "obscura" and not headed:
                        try:
                            context, page, obscura_proc = _start_obscura(
                                pw, profile_dir, obscura_path)
                            engine = "obscura"
                        except Exception as e:  # noqa: BLE001 — fall back
                            print(f"browser worker: obscura start failed "
                                  f"({e}); falling back to Chromium",
                                  file=sys.stderr)
                            fallback_note = f"obscura unavailable ({e}); " \
                                          "fell back to Chromium"
                            context = page = obscura_proc = None
                    if context is None:
                        context, page = _start_chromium(
                            pw, profile_dir, proxy, ignore_https_errors,
                            headed)
                        engine = "chromium"
                    _tab_state["known"].clear()
                    _tab_state["watched"].clear()
                    _tab_state["refs"] = list(context.pages)
                    for _p in context.pages:
                        _tab_state["known"].add(id(_p))
                    _watch(page)
                    reply = {"ok": True, "started": True, "headed": headed,
                             "engine": engine}
                    if fallback_note:
                        reply["note"] = fallback_note
                    _reply(reply)
                elif name == "open":
                    # commit = navigation started; then best-effort
                    # domcontentloaded. Waiting only on
                    # domcontentloaded hung on heavy pages (GitHub)
                    # past the parent timeout, so the worker never
                    # answered and got killed (Dec 15 issue).
                    page.goto(str(cmd.get("url", "")),
                              wait_until="commit", timeout=30000)
                    with contextlib.suppress(Exception):  # page still loading
                        page.wait_for_load_state(
                            "domcontentloaded", timeout=10000)
                    _front(page, headed)
                    _txt = _ready_text(page)
                    _reply({"ok": True, "title": page.title(),
                            "url": page.url, "text": _txt,
                            "engine": engine, "headed": headed,
                            "wall": _wall(page),
                            **_truth_extras(switched, _txt)})
                elif name == "read":
                    _front(page, headed)
                    _txt = _ready_text(page)
                    _reply({"ok": True, "title": page.title(),
                            "url": page.url, "text": _txt,
                            "engine": engine, "headed": headed,
                            "wall": _wall(page),
                            **_truth_extras(switched, _txt)})
                elif name == "wait":
                    _reply(_do_wait(page, cmd))
                elif name == "screenshot":
                    # Lane K (4.5): capture the open page as PNG.
                    # Bytes travel as base64 on the worker protocol
                    # only — the parent saves them to disk and hands
                    # the model metadata, never the blob.
                    shot = page.screenshot(full_page=False)
                    viewport = page.viewport_size or {}
                    _reply({"ok": True,
                            "png_base64": base64.b64encode(shot).decode("ascii"),
                            "bytes": len(shot),
                            "width": viewport.get("width"),
                            "height": viewport.get("height"),
                            "url": page.url, "title": page.title(),
                            "wall": _wall(page)})
                elif name == "snapshot":
                    _reply(_do_snapshot(page, engine))
                elif name == "ref":
                    _reply(_do_ref(page, cmd))
                elif name == "describe":
                    # P0: describe an element WITHOUT acting on it —
                    # the gate uses this at approval time so the card
                    # can name the real element (visible text /
                    # aria-label / tag) on the real page, instead of
                    # the raw CSS selector. Nothing is clicked/filled.
                    selector = str(cmd.get("selector", ""))
                    loc = page.locator(selector).first
                    try:
                        text = loc.inner_text(timeout=5000) or ""
                    except Exception:  # noqa: BLE001 — no readable text
                        text = ""
                    try:
                        tag = loc.evaluate("el => el.tagName") or ""
                    except Exception:  # noqa: BLE001 — tag unreadable
                        tag = ""
                    _reply({"ok": True,
                            "element": {
                                "tag": str(tag),
                                "text": str(text)[:200],
                                "aria_label": loc.get_attribute("aria-label") or "",
                                "href": loc.get_attribute("href") or "",
                                "type": loc.get_attribute("type") or "",
                                "name": loc.get_attribute("name") or "",
                                "id": loc.get_attribute("id") or "",
                            },
                            "url": page.url, "title": page.title()})
                elif name == "click":
                    selector = str(cmd.get("selector", ""))
                    loc = page.locator(selector).first
                    try:
                        text = loc.inner_text(timeout=5000) or ""
                    except Exception:  # noqa: BLE001 — no readable text
                        text = ""
                    aria = loc.get_attribute("aria-label") or ""
                    href = loc.get_attribute("href") or ""
                    _target = (loc.get_attribute("target") or "").lower()
                    _pages_before = len(context.pages)
                    try:
                        tag = loc.evaluate("el => el.tagName") or ""
                    except Exception:  # noqa: BLE001 — tag unreadable
                        tag = ""
                    if is_purchase_target(text, aria, href):
                        _reply({"ok": False,
                                "error": "purchase actions are not allowed "
                                         "through the browser"})
                        continue
                    via = "playwright"
                    try:
                        loc.click(timeout=10000)
                    except PlaywrightError:
                        # Obscura v0.2.8 lays out an element right
                        # after a <button> with a zero rect, so
                        # Playwright's visibility check fails on a
                        # real, clickable element. For the obscura
                        # engine only, fall back to a JS click and
                        # say so in the reply. Chromium keeps the
                        # strict Playwright click.
                        if engine != "obscura":
                            raise
                        url_before = page.url
                        clicked = page.evaluate(
                            "(sel) => { const el = document.querySelector(sel);"
                            " if (!el) return false; el.click(); return true; }",
                            selector,
                        )
                        if not clicked:
                            raise
                        via = "js-click"
                        # A JS click returns before the browser starts
                        # navigating, so the wait_for_load_state below
                        # would see the old document and return at
                        # once. Give a navigation a moment to begin;
                        # a click that does not navigate just times
                        # this out and the reply keeps the current URL.
                        with contextlib.suppress(PlaywrightError):
                            page.wait_for_url(
                                lambda u, _before=url_before: u != _before,
                                timeout=2000)
                    # A click may open a new tab (target=_blank,
                    # window.open): follow it, the user sees it too.
                    _await_new_tab(
                        context, page, _pages_before,
                        _NEW_TAB_WAIT_S if _target == "_blank"
                        else _QUICK_TAB_WAIT_S)
                    page, _sw = _resync(context, page)
                    switched = switched or _sw
                    # The page may not navigate; that is fine.
                    with contextlib.suppress(PlaywrightError):
                        page.wait_for_load_state(
                            "domcontentloaded", timeout=5000)
                    _front(page, headed)
                    _txt = _ready_text(page)
                    _reply({"ok": True, "url": page.url,
                            "title": page.title(), "via": via,
                            "text": _txt, "headed": headed,
                            **_truth_extras(switched, _txt),
                            "element": {"tag": str(tag),
                                        "text": str(text)[:200],
                                        "aria_label": aria,
                                        "href": href},
                            "wall": _wall(page)})
                elif name == "fill":
                    selector = str(cmd.get("selector", ""))
                    value = str(cmd.get("value", ""))
                    # Phase 7 hard block: no flag can open a credential
                    # field. Dot never types a password or a code; the
                    # user does, in the window (takeover).
                    allow = False
                    loc = page.locator(selector).first
                    try:
                        _fill_text = loc.inner_text(timeout=5000) or ""
                    except Exception:  # noqa: BLE001 — no readable text
                        _fill_text = ""
                    try:
                        _fill_tag = loc.evaluate("el => el.tagName") or ""
                    except Exception:  # noqa: BLE001 — tag unreadable
                        _fill_tag = ""
                    _fill_aria = loc.get_attribute("aria-label") or ""
                    if is_credential_field(
                        loc.get_attribute("type") or "",
                        loc.get_attribute("name") or "",
                        loc.get_attribute("id") or "",
                        loc.get_attribute("autocomplete") or "",
                    ) and not allow:
                        _reply({"ok": False,
                                "error": "this field looks like a login or "
                                         "one-time-code field — the user must "
                                         "explicitly ask for credentials to "
                                         "be entered"})
                        continue
                    loc.fill(value, timeout=10000)
                    pressed = False
                    if cmd.get("press_enter") is True:
                        # Submit the way a person does: Enter in the
                        # box. A search box navigates; give that
                        # navigation a moment, then read the new page.
                        loc.press("Enter", timeout=10000)
                        pressed = True
                        _settle(page)
                    page, _sw = _resync(context, page)
                    switched = switched or _sw
                    _front(page, headed)
                    _txt = _ready_text(page)
                    _reply({"ok": True, "url": page.url,
                            "title": _page_title(page),
                            "text": _txt, "headed": headed,
                            **_truth_extras(switched, _txt),
                            "pressed_enter": pressed,
                            "element": {"tag": str(_fill_tag),
                                        "text": str(_fill_text)[:200],
                                        "aria_label": _fill_aria},
                            "wall": _wall(page)})
                elif name == "download":
                    url = str(cmd.get("url", ""))
                    downloads_dir = Path(str(cmd.get("downloads_dir", ".")))
                    resp = context.request.get(url, timeout=30000)
                    if resp.status != 200:
                        _reply({"ok": False,
                                "error": f"download failed: HTTP {resp.status}"})
                        continue
                    ctype = (resp.headers.get("content-type") or "").lower()
                    if ctype.startswith("text/html"):
                        _reply({"ok": False,
                                "error": "this URL serves a web page, "
                                         "not a file"})
                        continue
                    filename = (
                        _filename_from_headers(resp.headers)
                        or Path(urlparse(url).path).name
                        or "download"
                    )
                    filename = safe_filename(filename)
                    downloads_dir.mkdir(parents=True, exist_ok=True)
                    target = downloads_dir / filename
                    target.write_bytes(resp.body())
                    _reply({"ok": True, "path": str(target),
                            "filename": filename,
                            "bytes": target.stat().st_size})
                elif name == "status":
                    _reply({"ok": True, "running": True,
                            "url": page.url if page else None,
                            "title": page.title() if page else None,
                            "engine": engine, "headed": headed})
                elif name == "close":
                    _reply({"ok": True, "closed": True})
                    break
                else:
                    _reply({"ok": False, "error": f"unknown command: {name}"})
            except Exception as e:  # noqa: BLE001 — a bad command is data
                _reply({"ok": False, "error": str(e)[:500]})
    finally:
        # Shutdown must not crash.
        if context is not None:
            with contextlib.suppress(PlaywrightError):
                context.close()
        if pw is not None:
            with contextlib.suppress(PlaywrightError):
                pw.stop()
        if obscura_proc is not None:
            with contextlib.suppress(Exception):
                obscura_proc.terminate()
                obscura_proc.wait(timeout=5)
            if obscura_proc.poll() is None:
                with contextlib.suppress(Exception):
                    obscura_proc.kill()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
