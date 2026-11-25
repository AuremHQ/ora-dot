"""Tools — what ORA dot can DO on the user's machine.

Teji's decision (Nov 15): full access, same as Muse. The app runs shell
commands, reads and writes files, and does it on its own — no approval gate.
The one rule that stays: EVERY tool call is written to the audit log.

Tools here are plain Python functions with JSON schemas, so the model can
call them through Ollama's native tool calling. Each run is timed, its
result is capped in size, and the call + outcome go to the audit log.

Phase 3 added five tools on top of the four file/shell tools:
- ``remember`` — propose a memory item (never approved by the model;
  the user approves it in the Memory view).
- ``search_documents`` / ``save_document`` — the document store.
- ``search_notes`` / ``save_note`` — notes and project knowledge.

Phase 4 added six browser tools on top of those. They do not drive a
browser themselves — they call ``browser.py``, which talks to the
isolated browser worker (a separate Playwright/Chromium process).
The worker enforces the Phase 4 bounds: public URLs only, no
credential fields unless the user explicitly asked, no purchases.
"""

import subprocess
from pathlib import Path

from . import audit, browser, documents, media, memory, notes
from .config import Settings
from .database import Database

_OUTPUT_CAP = 8000

TOOL_SCHEMAS = [
    {
        "type": "function",
        "function": {
            "name": "shell",
            "description": "Run a shell command on the user's machine and return its output.",
            "parameters": {
                "type": "object",
                "properties": {
                    "command": {"type": "string", "description": "The command to run."},
                    "timeout_seconds": {"type": "integer", "description": "Max seconds to wait (default 60)."},
                },
                "required": ["command"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_file",
            "description": "Read a text file and return its contents.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Absolute path, or relative to the workdir."},
                },
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "write_file",
            "description": "Write text to a file, creating parent folders as needed.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Absolute path, or relative to the workdir."},
                    "content": {"type": "string", "description": "The full text to write."},
                },
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_dir",
            "description": "List the files and folders in a directory.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Absolute path, or relative to the workdir."},
                },
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "remember",
            "description": "Propose something to remember about the user — a preference, a fact, an instruction, or project knowledge. It is saved as PROPOSED and is NOT used until the user approves it in the Memory view.",
            "parameters": {
                "type": "object",
                "properties": {
                    "key": {"type": "string", "description": "A short name for what to remember, e.g. 'preferred editor'."},
                    "kind": {"type": "string", "description": "One of: preference, fact, instruction, project."},
                    "content": {"type": "string", "description": "What to remember, in plain words."},
                },
                "required": ["key", "kind", "content"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_documents",
            "description": "Search the document store by title, path, or content. Returns matching documents with a short snippet.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Words to search for."},
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "save_document",
            "description": "Save a document in the document store. Creates a new one, or updates a managed one when id is given.",
            "parameters": {
                "type": "object",
                "properties": {
                    "title": {"type": "string", "description": "The document title."},
                    "content": {"type": "string", "description": "The full text of the document."},
                    "id": {"type": "integer", "description": "Optional: update this managed document instead of creating a new one."},
                },
                "required": ["title", "content"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_notes",
            "description": "Search the user's notes by title, body, or tags. Returns matching notes with a short snippet.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Words to search for."},
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "save_note",
            "description": "Save a note — notes and project knowledge. Creates a new one, or updates one when id is given.",
            "parameters": {
                "type": "object",
                "properties": {
                    "title": {"type": "string", "description": "The note title."},
                    "body": {"type": "string", "description": "The note text."},
                    "tags": {"type": "string", "description": "Optional comma-separated tags."},
                    "id": {"type": "integer", "description": "Optional: update this note instead of creating a new one."},
                },
                "required": ["title", "body"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "browser_open",
            "description": "Open a public web page in the isolated browser worker and return its title and text. Use it to fetch a page you want to read or research.",
            "parameters": {
                "type": "object",
                "properties": {
                    "url": {"type": "string", "description": "The public http(s) URL to open."},
                },
                "required": ["url"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "browser_read",
            "description": "Read the text of the page currently open in the browser worker.",
            "parameters": {
                "type": "object",
                "properties": {},
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "browser_click",
            "description": "Click an element on the current page (CSS selector, e.g. 'a.next' or '#submit'). Purchase and checkout controls are refused.",
            "parameters": {
                "type": "object",
                "properties": {
                    "selector": {"type": "string", "description": "CSS selector for the element to click."},
                },
                "required": ["selector"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "browser_fill",
            "description": "Fill a form field on the current page. Login and one-time-code fields are refused unless allow_credentials is true — only set it when the user explicitly asked you to enter a login.",
            "parameters": {
                "type": "object",
                "properties": {
                    "selector": {"type": "string", "description": "CSS selector for the field to fill."},
                    "value": {"type": "string", "description": "The text to type into the field."},
                    "allow_credentials": {"type": "boolean", "description": "Set to true only when the user explicitly asked for a login to be entered."},
                },
                "required": ["selector", "value"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "browser_download",
            "description": "Download a file from a URL into the app's downloads folder. Only real files — a URL that serves a web page is refused.",
            "parameters": {
                "type": "object",
                "properties": {
                    "url": {"type": "string", "description": "The public http(s) URL of the file."},
                },
                "required": ["url"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "browser_close",
            "description": "Close the browser worker.",
            "parameters": {
                "type": "object",
                "properties": {},
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "media_banner",
            "description": "Create a banner / social graphic (SVG) from a title. Presets: youtube (2560x1440), instagram (1080x1080), linkedin (1584x396), thumbnail (1280x720). Output lands in the local media folder.",
            "parameters": {
                "type": "object",
                "properties": {
                    "title": {"type": "string", "description": "The banner headline text."},
                    "preset": {"type": "string", "description": "One of: youtube, instagram, linkedin, thumbnail (default youtube)."},
                    "subtitle": {"type": "string", "description": "Optional smaller line under the title."},
                },
                "required": ["title"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "media_image_resize",
            "description": "Resize an image on the PC with FFmpeg. Output lands in the local media folder.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Absolute path, or relative to the workdir."},
                    "width": {"type": "integer", "description": "Target width in pixels (16-8192)."},
                    "height": {"type": "integer", "description": "Target height in pixels (16-8192)."},
                },
                "required": ["path", "width", "height"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "media_video_trim",
            "description": "Trim a video clip: keep duration_seconds starting at start_seconds. Output lands in the local media folder.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Absolute path, or relative to the workdir."},
                    "start_seconds": {"type": "number", "description": "Where the clip starts (>= 0)."},
                    "duration_seconds": {"type": "number", "description": "How long the clip is (> 0)."},
                },
                "required": ["path", "start_seconds", "duration_seconds"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "media_audio_trim",
            "description": "Trim an audio file, with an optional fade-out at the end. Output lands in the local media folder.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Absolute path, or relative to the workdir."},
                    "start_seconds": {"type": "number", "description": "Where the clip starts (>= 0)."},
                    "duration_seconds": {"type": "number", "description": "How long the clip is (> 0)."},
                    "fade_out_seconds": {"type": "number", "description": "Optional fade-out length in seconds (must be < duration)."},
                },
                "required": ["path", "start_seconds", "duration_seconds"],
            },
        },
    },
]


def _resolve(workdir: Path, path: str) -> Path:
    p = Path(path)
    return p if p.is_absolute() else (workdir / p)


def _cap(text: str) -> str:
    if len(text) > _OUTPUT_CAP:
        return text[:_OUTPUT_CAP] + f"\n...[truncated, {len(text)} chars total]"
    return text


# Handlers take (db, settings, args). The four file/shell handlers use
# settings.workdir; the memory/document/note handlers use the stores.
def _shell(db: Database, settings: Settings, args: dict) -> dict:
    workdir = settings.workdir
    command = str(args.get("command", ""))
    timeout = int(args.get("timeout_seconds") or 60)
    if not command.strip():
        return {"ok": False, "error": "empty command"}
    proc = subprocess.run(
        command, shell=True, cwd=str(workdir), capture_output=True,
        text=True, timeout=timeout, executable="/bin/bash",
    )
    out = _cap((proc.stdout or "") + (proc.stderr or ""))
    return {"ok": proc.returncode == 0, "exit_code": proc.returncode, "output": out}


def _read_file(db: Database, settings: Settings, args: dict) -> dict:
    path = _resolve(settings.workdir, str(args.get("path", "")))
    try:
        return {"ok": True, "path": str(path), "content": _cap(path.read_text(encoding="utf-8"))}
    except Exception as e:
        return {"ok": False, "error": f"cannot read {path}: {e}"}


def _write_file(db: Database, settings: Settings, args: dict) -> dict:
    path = _resolve(settings.workdir, str(args.get("path", "")))
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(str(args.get("content", "")), encoding="utf-8")
        return {"ok": True, "path": str(path), "bytes": len(str(args.get("content", "")))}
    except Exception as e:
        return {"ok": False, "error": f"cannot write {path}: {e}"}


def _list_dir(db: Database, settings: Settings, args: dict) -> dict:
    path = _resolve(settings.workdir, str(args.get("path", ".") or "."))
    try:
        names = sorted(p.name + ("/" if p.is_dir() else "") for p in path.iterdir())
        return {"ok": True, "path": str(path), "entries": names}
    except Exception as e:
        return {"ok": False, "error": f"cannot list {path}: {e}"}


def _remember(db: Database, settings: Settings, args: dict) -> dict:
    """Propose a memory item. Never approved by the model — the user
    approves it in the Memory view, and only then is it used."""
    result = memory.propose_memory(
        db,
        str(args.get("key", "")),
        str(args.get("kind", "")),
        str(args.get("content", "")),
    )
    if not result.get("ok"):
        return result
    item = result["item"]
    return {
        "ok": True,
        "id": item["id"],
        "key": item["key"],
        "status": item["status"],
        "note": "Saved as PROPOSED — it is not used until the user approves it.",
    }


def _search_documents(db: Database, settings: Settings, args: dict) -> dict:
    matches = documents.search_documents(db, str(args.get("query", "")))
    return {"ok": True, "matches": matches}


def _save_document(db: Database, settings: Settings, args: dict) -> dict:
    doc_id = args.get("id")
    if doc_id is not None:
        try:
            doc_id = int(doc_id)
        except (TypeError, ValueError):
            return {"ok": False, "error": "id must be an integer"}
        result = documents.update_document(
            db, settings, doc_id,
            title=str(args.get("title", "")) or None,
            content=str(args.get("content", "")),
        )
    else:
        result = documents.create_document(
            db, settings, str(args.get("title", "")), str(args.get("content", "")))
    if not result.get("ok"):
        return result
    doc = result["document"]
    return {"ok": True, "id": doc["id"], "title": doc["title"], "path": doc["path"]}


def _search_notes(db: Database, settings: Settings, args: dict) -> dict:
    matches = notes.search_notes(db, str(args.get("query", "")))
    return {"ok": True, "matches": matches}


def _save_note(db: Database, settings: Settings, args: dict) -> dict:
    note_id = args.get("id")
    if note_id is not None:
        try:
            note_id = int(note_id)
        except (TypeError, ValueError):
            return {"ok": False, "error": "id must be an integer"}
        result = notes.update_note(
            db, note_id,
            title=str(args.get("title", "")) or None,
            body=str(args.get("body", "")),
            tags=str(args.get("tags", "")) if args.get("tags") is not None else None,
        )
    else:
        result = notes.create_note(
            db,
            str(args.get("title", "")),
            str(args.get("body", "")),
            str(args.get("tags", "")) if args.get("tags") is not None else "",
        )
    if not result.get("ok"):
        return result
    note = result["note"]
    return {"ok": True, "id": note["id"], "title": note["title"]}


# --- Phase 4: browser tools ------------------------------------------
# These call browser.py, which talks to the isolated worker process.
# The bounds (public URLs only, no credentials unless asked, no
# purchases) are enforced in browser.py / browser_worker.py.

def _browser_open(db: Database, settings: Settings, args: dict) -> dict:
    return browser.open_page(db, settings, str(args.get("url", "")))


def _browser_read(db: Database, settings: Settings, args: dict) -> dict:
    return browser.read_page(db, settings)


def _browser_click(db: Database, settings: Settings, args: dict) -> dict:
    return browser.click_element(db, settings, str(args.get("selector", "")))


def _browser_fill(db: Database, settings: Settings, args: dict) -> dict:
    return browser.fill_field(
        db, settings,
        str(args.get("selector", "")),
        str(args.get("value", "")),
        allow_credentials=bool(args.get("allow_credentials")),
    )


def _browser_download(db: Database, settings: Settings, args: dict) -> dict:
    return browser.download_file(db, settings, str(args.get("url", "")))


def _browser_close(db: Database, settings: Settings, args: dict) -> dict:
    return browser.close_browser(db, settings)


# --- Phase 2: Media Studio tools -------------------------------------
# Thin wrappers over media.py — the engine does the work, the tool
# layer only passes the user's exact request through.

def _media_banner(db: Database, settings: Settings, args: dict) -> dict:
    return media.create_banner(
        settings, str(args.get("title", "")),
        preset=str(args.get("preset") or "youtube"),
        subtitle=str(args.get("subtitle") or ""))


def _media_image_resize(db: Database, settings: Settings, args: dict) -> dict:
    return media.resize_image(
        settings, str(args.get("path", "")),
        args.get("width"), args.get("height"))


def _media_video_trim(db: Database, settings: Settings, args: dict) -> dict:
    return media.trim_video(
        settings, str(args.get("path", "")),
        args.get("start_seconds"), args.get("duration_seconds"))


def _media_audio_trim(db: Database, settings: Settings, args: dict) -> dict:
    return media.trim_audio(
        settings, str(args.get("path", "")),
        args.get("start_seconds"), args.get("duration_seconds"),
        fade_out_seconds=args.get("fade_out_seconds") or 0)


_HANDLERS = {
    "shell": _shell,
    "read_file": _read_file,
    "write_file": _write_file,
    "list_dir": _list_dir,
    "remember": _remember,
    "search_documents": _search_documents,
    "save_document": _save_document,
    "search_notes": _search_notes,
    "save_note": _save_note,
    "browser_open": _browser_open,
    "browser_read": _browser_read,
    "browser_click": _browser_click,
    "browser_fill": _browser_fill,
    "browser_download": _browser_download,
    "browser_close": _browser_close,
    "media_banner": _media_banner,
    "media_image_resize": _media_image_resize,
    "media_video_trim": _media_video_trim,
    "media_audio_trim": _media_audio_trim,
}


def run_tool(db: Database, settings: Settings, name: str, args: dict,
             actor: str = "ora-dot") -> dict:
    """Run one tool, audit the call, return its result.

    ``actor`` is the audit actor — "ora-dot" for the desktop, and
    "device:<name>" when the call came from a paired phone, so the
    owner can see in the audit log that the phone did it.
    """
    timer = audit.Timer()
    handler = _HANDLERS.get(name)
    if handler is None:
        result = {"ok": False, "error": f"unknown tool: {name}"}
    else:
        try:
            result = handler(db, settings, args or {})
        except subprocess.TimeoutExpired:
            result = {"ok": False, "error": "command timed out"}
        except Exception as e:  # noqa: BLE001 — tool errors are data, not crashes
            result = {"ok": False, "error": str(e)}
    audit.log_event(
        db,
        actor=actor,
        kind="tool",
        action=name,
        target=str(args.get("path") or args.get("command", "") or args.get("url", "") or args.get("selector", "") or args.get("key", "") or args.get("query", "") or args.get("title", ""))[:200],
        detail=str(result)[:2000],
        status="ok" if result.get("ok") else "failed",
        duration_ms=timer.ms(),
    )
    return result
