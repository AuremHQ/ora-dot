"""Screenshots — capture + store (lane K, 4.5 / 4.6).

Two captures, one store:

- Browser screenshot (4.5): the page open in the isolated browser
  worker, via Playwright's ``page.screenshot()``. The PNG is saved
  under <data_dir>/screenshots/ — the tool result and the API carry
  metadata only (filename, size, page URL/title), never base64: the
  model cannot see pixels, so a base64 blob in its context would be
  pure cost. The user sees the picture in the Browser pane; Dot
  "understands" the page from its text (browser_read), and the UI
  says so plainly instead of claiming vision.
- Screen screenshot (4.6): the whole Windows desktop, via
  ``gui.screenshot()`` (pure ctypes + stdlib PNG encoding — no new
  dependency). On Linux this honestly reports that screen capture is
  Windows-only; there is no desktop here to capture.

A screenshot file is never written to the audit log and never leaves
the machine — it is served back to the frontend only through the
token-gated ``/api/browser/screenshots/{name}`` route, which refuses
any name that is not a plain file inside the screenshots folder.
"""

from datetime import UTC, datetime
from pathlib import Path

from . import audit, browser, gui
from .config import Settings
from .database import Database

_MAX_LIST = 50


def screenshots_dir(settings: Settings) -> Path:
    path = settings.data_dir / "screenshots"
    path.mkdir(parents=True, exist_ok=True)
    return path


def save_png(settings: Settings, png_bytes: bytes, prefix: str) -> dict:
    """Save PNG bytes. Returns {ok, filename, path, bytes}."""
    if not png_bytes:
        return {"ok": False, "error": "empty screenshot"}
    stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    name = f"{prefix}-{stamp}.png"
    target = screenshots_dir(settings) / name
    counter = 1
    while target.exists():
        counter += 1
        name = f"{prefix}-{stamp}-{counter}.png"
        target = screenshots_dir(settings) / name
    target.write_bytes(png_bytes)
    return {"ok": True, "filename": name, "path": str(target),
            "bytes": target.stat().st_size}


def list_screenshots(settings: Settings) -> list[dict]:
    """Saved screenshots, newest first — metadata only."""
    folder = screenshots_dir(settings)
    files = sorted(
        (p for p in folder.glob("*.png") if p.is_file()),
        key=lambda p: p.stat().st_mtime, reverse=True)
    return [{"filename": p.name, "bytes": p.stat().st_size,
             "path": str(p)}
            for p in files[:_MAX_LIST]]


def resolve_screenshot(settings: Settings, name: str) -> Path | None:
    """The file for a screenshot name, or None when the name is not a
    plain file inside the screenshots folder (no traversal)."""
    if not name or name != Path(name).name or "/" in name or "\\" in name:
        return None
    target = screenshots_dir(settings) / name
    try:
        inside = target.resolve().is_relative_to(
            screenshots_dir(settings).resolve())
    except ValueError:
        inside = False
    if not inside or not target.is_file():
        return None
    return target


def capture_browser_screenshot(db: Database, settings: Settings) -> dict:
    """Screenshot the page open in the browser worker.

    Returns {ok, filename, path, bytes, width, height, url, title} —
    or {ok: False, error} when no browser is running or the driver
    cannot screenshot (the browser-use driver has no screenshot yet,
    and the reply says so). The audit event carries metadata only.
    """
    timer = audit.Timer()
    try:
        result = browser.capture_page_screenshot(settings)
    except Exception as e:  # noqa: BLE001 — a failed capture is data
        result = {"ok": False, "error": str(e)}
    if not result.get("ok"):
        audit.log_event(db, actor="user", kind="screenshot",
                        action="browser", target="",
                        detail=f"error: {result.get('error', '')}",
                        status="failed", duration_ms=timer.ms())
        return result
    # Phase 5: the capture is from this bot's browser; the file
    # name says whose, so screenshots never mix between bots.
    bot_id = str(result.get("bot_id") or browser.resolve_bot_id())
    saved = save_png(settings, result["png_bytes"],
                     f"browser-{browser._safe_bot_id(bot_id)}")
    if not saved.get("ok"):
        return saved
    out = {"ok": True, "filename": saved["filename"],
           "path": saved["path"], "bytes": saved["bytes"],
           "bot_id": bot_id,
           "width": result.get("width"), "height": result.get("height"),
           "url": result.get("url", ""), "title": result.get("title", "")}
    audit.log_event(db, actor="user", kind="screenshot",
                    action="browser", target=out["url"],
                    detail=f"file={out['filename']} ({out['bytes']} bytes)",
                    status="ok", duration_ms=timer.ms())
    return out


def capture_screen(settings: Settings) -> dict:
    """Screenshot the whole desktop (Windows only — see gui.py).

    Returns {ok, filename, path, bytes, width, height} or
    {ok: False, error}. No audit event here: the API route logs it
    (the capture itself is a read the user asked for).
    """
    result = gui.screenshot()
    if not result.get("ok"):
        return result
    saved = save_png(settings, result["png_bytes"], "screen")
    if not saved.get("ok"):
        return saved
    return {"ok": True, "filename": saved["filename"],
            "path": saved["path"], "bytes": saved["bytes"],
            "width": result.get("width"), "height": result.get("height")}
