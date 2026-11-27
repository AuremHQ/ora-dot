"""Desktop shell state for ORA Dot — global hotkey, tray, pin, Ask Dot.

Pure standard-library logic, shared by three callers:

* the FastAPI desktop endpoints (``ora_dot.api.desktop``),
* the Windows tray companion (``desktop/dot_companion.py``),
* the Ask Dot shell handler (``desktop/ask_dot.py``).

Nothing here imports FastAPI, Windows APIs, or any third-party
package, so it is unit-testable on Linux and importable by the
companion without pulling the whole backend in.

Why this file exists: Dot is a web app served on loopback — there is
no Electron/Tauri shell. The desktop habits (summon from anywhere,
tray icon, right-click Ask Dot, always-on-top pin) therefore live in
two places: a small Windows-only companion process that owns the
hotkey + tray + window pin, and in-app pieces (command palette,
keyboard shortcuts, ``?ask=`` / ``?voice=1`` deep links) that work in
any browser. The server is the bridge between them: it stores the
hotkey/pin settings in ``<data_dir>/desktop-state.json`` and the
companion polls it.

House rules that bind this feature (Teji, strict, 2026-11-26):
nothing here acts on its own — a hotkey only OPENS Dot, it never
sends a message or approves anything; ``?ask=`` only PREFILLS the
composer, the user still presses Send; the pin only moves a window.
"""

import json
import re
import time
from pathlib import Path
from urllib.parse import parse_qs, quote, urlparse

STATE_FILE = "desktop-state.json"

# Defaults: Alt+Space summons Dot, Ctrl+Alt+V starts push-to-talk.
# Alt+Space is the G36 choice (Part E Week 4): the same chord
# PowerToys Run uses, so Windows users already know it. It does
# take over the system-menu chord while the companion runs — that is
# the trade-off, and both hotkeys are changeable in
# /api/desktop/settings. Ctrl+Alt is used for PTT (not Win+ or plain
# Ctrl) because Windows reserves Win+<key> for the shell and plain
# Ctrl+<letter> collides with the browser/app. Stored hotkeys are
# never force-migrated: an install that already saved Ctrl+Alt+D
# keeps it until the user changes it.
DEFAULT_HOTKEY = "alt+space"
DEFAULT_PTT_HOTKEY = "ctrl+alt+v"

# A companion that has not checked in for this long counts as gone —
# the web UI then says so plainly instead of pretending the tray works.
COMPANION_ALIVE_SECONDS = 20

# Ask Dot text is carried in a URL (?ask= / dot://ask?text=). Windows
# ShellExecute silently fails on very long URLs, so the handler caps
# the text and says so instead of opening a dead link.
MAX_ASK_CHARS = 1500

_MODIFIERS = ("ctrl", "alt", "shift", "win")

# Keys a global hotkey may end with: one letter/digit, an F-key,
# Space, or one of the common named keys. Enter/Tab/Escape are
# excluded on purpose — grabbing them globally would break typing.
# Space is allowed ONLY as a chord (a modifier is always required,
# see parse_hotkey): Alt+Space is the G36 summon chord, and a bare
# Space can never be registered.
_NAMED_KEYS = {
    "f1", "f2", "f3", "f4", "f5", "f6", "f7", "f8", "f9", "f10",
    "f11", "f12", "home", "end", "pageup", "pagedown", "insert",
    "delete", "up", "down", "left", "right", "space",
}

# Windows virtual-key codes for the named keys above (letters and
# digits are just their uppercase ASCII code; Space is 0x20).
_VK_NAMED = {
    "f1": 0x70, "f2": 0x71, "f3": 0x72, "f4": 0x73, "f5": 0x74,
    "f6": 0x75, "f7": 0x76, "f8": 0x77, "f9": 0x78, "f10": 0x79,
    "f11": 0x7A, "f12": 0x7B, "home": 0x24, "end": 0x23,
    "pageup": 0x21, "pagedown": 0x22, "insert": 0x2D,
    "delete": 0x2E, "up": 0x26, "down": 0x28, "left": 0x25,
    "right": 0x27, "space": 0x20,
}

# Win32 RegisterHotKey modifier flags (MOD_ALT=1, MOD_CONTROL=2,
# MOD_SHIFT=4, MOD_WIN=8).
_WIN_MOD_FLAGS = {"alt": 0x0001, "ctrl": 0x0002, "shift": 0x0004,
                  "win": 0x0008}


def parse_hotkey(text: str) -> dict:
    """Parse ``alt+space`` into ``{"ctrl": False, "alt": True,
    "shift": False, "win": False, "key": "space"}``.

    Raises ValueError with a plain-language reason for anything that
    cannot be a global hotkey: empty, no modifier (a bare key would
    steal normal typing), a modifier with no key, a duplicated part,
    or an unknown part.
    """
    if not isinstance(text, str) or not text.strip():
        raise ValueError("hotkey is empty — use e.g. alt+space")
    parts = [p.strip().lower() for p in text.strip().split("+")]
    if any(p == "" for p in parts):
        raise ValueError(f"hotkey {text!r} has an empty part")
    if len(set(parts)) != len(parts):
        raise ValueError(f"hotkey {text!r} repeats a part")
    mods = {m: False for m in _MODIFIERS}
    key = None
    for part in parts:
        if part in mods:
            mods[part] = True
        elif key is None and (
            re.fullmatch(r"[a-z0-9]", part) or part in _NAMED_KEYS
        ):
            key = part
        else:
            raise ValueError(
                f"hotkey {text!r}: {part!r} is not a modifier or a "
                "usable key (use a letter, digit, Space, or F1–F12)")
    if key is None:
        raise ValueError(
            f"hotkey {text!r} has modifiers but no key — "
            "add a key, e.g. alt+space")
    if not any(mods.values()):
        raise ValueError(
            f"hotkey {text!r} has no modifier — a bare key would "
            "steal normal typing; add ctrl or alt")
    return {**mods, "key": key}


def format_hotkey(parsed: dict) -> str:
    """Canonical form: modifiers in ctrl+alt+shift+win order, then
    the key — so ``Alt+Ctrl+D`` and ``ctrl+alt+d`` store as one."""
    parts = [m for m in _MODIFIERS if parsed.get(m)]
    parts.append(str(parsed["key"]).lower())
    return "+".join(parts)


def validate_hotkey(text: str) -> tuple[bool, str]:
    """Return (True, canonical) or (False, plain-language reason)."""
    try:
        return True, format_hotkey(parse_hotkey(text))
    except ValueError as e:
        return False, str(e)


def win32_hotkey(parsed: dict) -> tuple[int, int]:
    """(modifiers, virtual-key) for Win32 RegisterHotKey."""
    mods = 0
    for name, flag in _WIN_MOD_FLAGS.items():
        if parsed.get(name):
            mods |= flag
    key = str(parsed["key"]).lower()
    if key in _VK_NAMED:
        vk = _VK_NAMED[key]
    else:
        vk = ord(key.upper())
    return mods, vk


def default_state() -> dict:
    return {
        "hotkey": DEFAULT_HOTKEY,
        "ptt_hotkey": DEFAULT_PTT_HOTKEY,
        "pinned": False,
        "companion_seen_at": 0.0,
        "companion_hotkey": "",
        "companion_ptt_hotkey": "",
    }


def load_state(data_dir: Path) -> dict:
    """Read desktop-state.json; missing/corrupt file = defaults
    (a corrupt file never breaks startup — it is rewritten on the
    next save)."""
    state = default_state()
    try:
        raw = (Path(data_dir) / STATE_FILE).read_text(encoding="utf-8")
        saved = json.loads(raw)
        if isinstance(saved, dict):
            for key in state:
                if key in saved:
                    state[key] = saved[key]
    except (OSError, ValueError):
        pass
    # Stored values from an older build may be invalid — fall back
    # to the defaults rather than handing the companion a bad hotkey.
    for field, default in (("hotkey", DEFAULT_HOTKEY),
                           ("ptt_hotkey", DEFAULT_PTT_HOTKEY)):
        ok, _ = validate_hotkey(str(state.get(field, "")))
        if not ok:
            state[field] = default
    state["pinned"] = bool(state.get("pinned", False))
    return state


def save_state(data_dir: Path, state: dict) -> dict:
    path = Path(data_dir) / STATE_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(state, indent=2), encoding="utf-8")
    return state


def update_settings(data_dir: Path, hotkey: str | None = None,
                    ptt_hotkey: str | None = None) -> tuple[dict, list[str]]:
    """Validate + store new hotkeys. Returns (state, changed-fields).
    Raises ValueError with the plain reason for a bad hotkey — the
    old value stays stored."""
    state = load_state(data_dir)
    changed: list[str] = []
    for field, value in (("hotkey", hotkey),
                         ("ptt_hotkey", ptt_hotkey)):
        if value is None:
            continue
        ok, canonical = validate_hotkey(value)
        if not ok:
            raise ValueError(f"{field}: {canonical}")
        if state[field] != canonical:
            state[field] = canonical
            changed.append(field)
    if changed:
        save_state(data_dir, state)
    return state, changed


def set_pinned(data_dir: Path, pinned: bool) -> dict:
    state = load_state(data_dir)
    state["pinned"] = bool(pinned)
    return save_state(data_dir, state)


def record_heartbeat(data_dir: Path, hotkey: str = "",
                     ptt_hotkey: str = "") -> dict:
    """The companion calls this every poll so the UI knows the tray
    is alive and which hotkeys it actually registered."""
    state = load_state(data_dir)
    state["companion_seen_at"] = time.time()
    state["companion_hotkey"] = hotkey or ""
    state["companion_ptt_hotkey"] = ptt_hotkey or ""
    return save_state(data_dir, state)


def companion_alive(state: dict, now: float | None = None) -> bool:
    seen = float(state.get("companion_seen_at") or 0)
    return (now if now is not None else time.time()) - seen <= \
        COMPANION_ALIVE_SECONDS


def public_status(state: dict) -> dict:
    """What GET /api/desktop/status returns — no secrets, no paths."""
    return {
        "ok": True,
        "hotkey": state["hotkey"],
        "ptt_hotkey": state["ptt_hotkey"],
        "pinned": bool(state["pinned"]),
        "companion_alive": companion_alive(state),
        "companion_hotkey": state.get("companion_hotkey", ""),
        "companion_ptt_hotkey": state.get("companion_ptt_hotkey", ""),
    }


# --- Ask Dot deep links ---------------------------------------------------

def build_ask_url(base_url: str, text: str) -> str:
    """``http://127.0.0.1:8898/?ask=<encoded>`` — the page prefills
    the composer with the text; it never sends it."""
    text = (text or "").strip()
    if len(text) > MAX_ASK_CHARS:
        text = text[:MAX_ASK_CHARS]
    return f"{base_url.rstrip('/')}/?ask={quote(text, safe='')}"


def parse_dot_url(url: str) -> str | None:
    """Pull the text out of a ``dot://ask?text=...`` link (the
    protocol the installer registers). Returns None for anything
    that is not an Ask Dot link — the handler then says so instead
    of opening a wrong page."""
    try:
        parsed = urlparse(url.strip())
    except ValueError:
        return None
    if parsed.scheme.lower() != "dot" or parsed.netloc.lower() != "ask":
        return None
    text = parse_qs(parsed.query).get("text", [""])[0]
    return text.strip() or None


def ask_text_for_path(path: str) -> str:
    """What the Explorer right-click menu prefills for one file or
    folder: the path, as a question — Dot reads the file itself
    (gated, like any file read) after the user presses Send."""
    return f"Ask Dot about this file: {path}"
