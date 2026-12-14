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
import json
import re
import sys
from pathlib import Path
from urllib.parse import urlparse

from .wall_detection import detect_wall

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


def _page_text(page) -> str:
    try:
        text = page.inner_text("body") or ""
    except Exception:  # noqa: BLE001 — some pages have no readable body
        text = ""
    if len(text) > _TEXT_CAP:
        text = text[:_TEXT_CAP] + f"\n...[truncated, {len(text)} chars total]"
    return text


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

    context = None
    page = None
    pw = None
    headed = False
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
                if name == "start":
                    if context is not None:
                        _reply({"ok": True, "started": True,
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
                    pw = sync_playwright().start()
                    context = pw.chromium.launch_persistent_context(
                        profile_dir,
                        headless=not headed,
                        args=["--no-sandbox", "--disable-dev-shm-usage"],
                        proxy=proxy,
                        ignore_https_errors=ignore_https_errors,
                    )
                    page = _initial_page(context)
                    _reply({"ok": True, "started": True, "headed": headed})
                elif name == "open":
                    page.goto(str(cmd.get("url", "")),
                              wait_until="domcontentloaded", timeout=30000)
                    _reply({"ok": True, "title": page.title(),
                            "url": page.url, "text": _page_text(page),
                            "wall": _wall(page)})
                elif name == "read":
                    _reply({"ok": True, "title": page.title(),
                            "url": page.url, "text": _page_text(page),
                            "wall": _wall(page)})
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
                    try:
                        tag = loc.evaluate("el => el.tagName") or ""
                    except Exception:  # noqa: BLE001 — tag unreadable
                        tag = ""
                    if is_purchase_target(text, aria, href):
                        _reply({"ok": False,
                                "error": "purchase actions are not allowed "
                                         "through the browser"})
                        continue
                    loc.click(timeout=10000)
                    # The page may not navigate; that is fine.
                    with contextlib.suppress(PlaywrightError):
                        page.wait_for_load_state(
                            "domcontentloaded", timeout=5000)
                    _reply({"ok": True, "url": page.url,
                            "title": page.title(),
                            "element": {"tag": str(tag),
                                        "text": str(text)[:200],
                                        "aria_label": aria,
                                        "href": href},
                            "wall": _wall(page)})
                elif name == "fill":
                    selector = str(cmd.get("selector", ""))
                    value = str(cmd.get("value", ""))
                    allow = bool(cmd.get("allow_credentials"))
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
                    _reply({"ok": True, "url": page.url,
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
                            "headed": headed})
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
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
