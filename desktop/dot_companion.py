"""ORA Dot tray companion (Windows only).

A small standard-library-only process that gives the browser-served
Dot app its desktop habits. It is started by launch-ora-dot.bat
(after the server answers /api/health) and stops itself when the
server goes away, so it never outlives the app.

What it owns — and nothing else:

* Tray icon + menu: Open Dot, New chat, Voice (push-to-talk),
  Pin window on top, Quit tray. The icon is the stock application
  icon until a branded Dot .ico ships (one-line change in
  ``_tray_icon``).
* Global hotkey summon: Alt+Space opens Dot in the browser from
  anywhere on the PC (G36, Part E Week 4 — the same chord PowerToys
  Run uses; the browser focuses the existing Dot tab for the same
  URL). Ctrl+Alt+V opens Dot on the Voice pane and starts
  push-to-talk through the EXISTING browser speech path — this file
  never records audio itself (voice recording belongs to the voice
  lane). Both hotkeys are changeable in /api/desktop/settings; a
  hotkey another app already owns fails to register and is reported
  once via balloon instead of silently doing nothing.
* Always-on-top pin: finds the browser window titled "ORA Dot" and
  toggles WS_EX_TOPMOST on it. The pinned state lives on the server
  (GET/POST /api/desktop/pin) so the web UI and the tray agree.
* Heartbeat: POST /api/desktop/heartbeat every poll so the web UI
  can say honestly whether the tray is alive.

It never sends a message, never approves anything, never acts on
its own: a hotkey only OPENS a page. It reads the per-install
desktop token from ``<data_dir>/desktop-token`` (same file the
server wrote, readable only by this computer's user) and sends it
as the ``x-ora-dot-token`` header, the sanctioned pattern for local
API clients (see ora_dot/access.py).

Windows-only at runtime: on any other OS ``main()`` prints that
plainly and exits 2, and importing this module never touches Win32
(the ctypes bindings live behind ``_win32()``). ``--check`` validates
the hotkeys + token file and exits without creating a tray icon —
that is the PC smoke test. ``--version`` prints the app version.
"""

import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

# Layout: <install>/desktop/dot_companion.py, backend at <install>/backend.
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot.desktop import (  # noqa: E402
    DEFAULT_HOTKEY,
    DEFAULT_PTT_HOTKEY,
    format_hotkey,
    load_state,
    parse_hotkey,
    win32_hotkey,
)

APP_NAME = "ORA Dot"
MUTEX_NAME = "ORA-dot-companion"
BASE_URL = os.environ.get("ORA_DOT_BASE_URL", "http://127.0.0.1:8898")
POLL_SECONDS = 5
MAX_HEALTH_FAILURES = 6  # ~30 s of server silence, then exit

HOTKEY_SUMMON_ID = 1
HOTKEY_PTT_ID = 2

# Tray menu command IDs.
CMD_OPEN = 101
CMD_NEW_CHAT = 102
CMD_VOICE = 103
CMD_PIN = 104
CMD_QUIT = 105

WM_TRAY = 0x8001
WM_HOTKEY_MSG = 0x0312
WM_TIMER_MSG = 0x0113
WM_COMMAND_MSG = 0x0111


def app_version() -> str:
    """The app version, from backend/ora_dot/__init__.py — one source.
    Falls back to 0.1.0 when the file cannot be read."""
    try:
        text = (Path(__file__).resolve().parents[1] / "backend"
                / "ora_dot" / "__init__.py").read_text(encoding="utf-8")
        m = re.search(r'__version__\s*=\s*"([^"]+)"', text)
        if m:
            return m.group(1)
    except OSError:
        pass
    return "0.1.0"


def data_dir() -> Path:
    """Where the server keeps its state: ORA_DOT_DATA_DIR, else the
    per-user app-data folder the installer/launcher use."""
    env = os.environ.get("ORA_DOT_DATA_DIR", "").strip()
    if env:
        return Path(env)
    local = os.environ.get("LOCALAPPDATA", "")
    if local:
        return Path(local) / "ORA dot" / "data"
    return Path.home() / ".ora-dot" / "data"


def read_desktop_token(directory: Path) -> str:
    """The per-install token the server wrote to data/desktop-token.
    Empty string when there is none yet (first run, before setup)."""
    try:
        return (Path(directory) / "desktop-token").read_text(
            encoding="utf-8").strip()
    except OSError:
        return ""


def _request(base_url: str, path: str, token: str,
             method: str = "GET", body: dict | None = None) -> dict:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(base_url.rstrip("/") + path, data=data,
                                 method=method)
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("x-ora-dot-token", token)
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return json.loads(r.read().decode("utf-8") or "{}")
    except urllib.error.HTTPError as e:
        try:
            return json.loads(e.read().decode("utf-8") or "{}")
        except (ValueError, OSError):
            return {"ok": False, "error": f"HTTP {e.code}"}
    except (urllib.error.URLError, OSError, ValueError) as e:
        return {"ok": False, "error": str(e)}


def server_is_up(base_url: str, token: str) -> bool:
    """True when /api/health answers at all — 200, or 401 from the
    token gate (same rule as the launcher)."""
    try:
        req = urllib.request.Request(base_url.rstrip("/") + "/api/health",
                                     method="GET")
        if token:
            req.add_header("x-ora-dot-token", token)
        urllib.request.urlopen(req, timeout=5)
        return True
    except urllib.error.HTTPError as e:
        return e.code in (200, 401)
    except (urllib.error.URLError, OSError, ValueError):
        return False


def check_config(directory: Path) -> tuple[bool, list[str]]:
    """--check: hotkeys parse, token file readable. Returns
    (ok, problems) — never touches Win32."""
    problems: list[str] = []
    state = load_state(directory)
    for field in ("hotkey", "ptt_hotkey"):
        try:
            parse_hotkey(str(state.get(field, "")))
        except ValueError as e:
            problems.append(f"{field}: {e}")
    if state.get("hotkey") == state.get("ptt_hotkey"):
        problems.append("hotkey and ptt_hotkey are the same — "
                        "summon and push-to-talk would collide")
    token = read_desktop_token(directory)
    if not token:
        problems.append("desktop-token file is missing or empty — "
                        "start ORA Dot once so the server writes it")
    return (not problems, problems)


def open_dot(base_url: str, query: str = "") -> None:
    """Open Dot in the default browser (Windows: os.startfile —
    the browser focuses the existing Dot tab for the same URL)."""
    url = base_url.rstrip("/") + "/" + query
    if os.name == "nt":
        os.startfile(url)  # noqa: S606 — loopback Dot URL, built above
    else:
        import webbrowser
        webbrowser.open(url)


# --- Win32 bindings (Windows only; import-safe on Linux) ---------------

def _win32():
    """ctypes handles, or a plain RuntimeError on non-Windows."""
    if os.name != "nt":
        raise RuntimeError("dot_companion runs on Windows only")
    import ctypes
    from ctypes import wintypes

    return ctypes, wintypes


class Companion:
    """The tray icon, hotkeys, and poll loop. Windows only."""

    def __init__(self, base_url: str = BASE_URL,
                 directory: Path | None = None):
        self.base_url = base_url
        self.directory = directory or data_dir()
        self.token = read_desktop_token(self.directory)
        self.state = load_state(self.directory)
        self.health_failures = 0
        self.registered: dict[int, str] = {}  # hotkey id -> canonical
        self.pinned = bool(self.state.get("pinned", False))
        self.hwnd = None
        self._ctypes = None
        self._wintypes = None

    # -- Win32 setup ----------------------------------------------------
    def _load(self):
        self._ctypes, self._wintypes = _win32()
        ctypes, wintypes = self._ctypes, self._wintypes
        self.user32 = ctypes.windll.user32
        self.shell32 = ctypes.windll.shell32
        self.kernel32 = ctypes.windll.kernel32
        self.WNDPROC = ctypes.WINFUNCTYPE(
            wintypes.LRESULT, wintypes.HWND, wintypes.UINT,
            wintypes.WPARAM, wintypes.LPARAM)

    def _create_window(self):
        ctypes, wintypes = self._ctypes, self._wintypes
        user32 = self.user32

        class WNDCLASS(ctypes.Structure):
            _fields_ = [
                ("style", wintypes.UINT),
                ("lpfnWndProc", self.WNDPROC),
                ("cbClsExtra", ctypes.c_int),
                ("cbWndExtra", ctypes.c_int),
                ("hInstance", wintypes.HINSTANCE),
                ("hIcon", wintypes.HICON),
                ("hCursor", wintypes.HCURSOR),
                ("hbrBackground", wintypes.HBRUSH),
                ("lpszMenuName", wintypes.LPCWSTR),
                ("lpszClassName", wintypes.LPCWSTR),
            ]

        self._wndproc = self.WNDPROC(self._on_message)
        hinst = self.kernel32.GetModuleHandleW(None)
        cls = WNDCLASS(0, self._wndproc, 0, 0, hinst, None, None, None,
                       None, "ORADotCompanion")
        if not user32.RegisterClassW(ctypes.byref(cls)):
            raise RuntimeError("could not register the companion window")
        self.hwnd = user32.CreateWindowExW(
            0, "ORADotCompanion", "ORA Dot companion", 0,
            0, 0, 0, 0, None, None, hinst, None)
        if not self.hwnd:
            raise RuntimeError("could not create the companion window")

    # -- Tray icon --------------------------------------------------------
    def _tray_icon(self):
        # Stock application icon. A branded Dot .ico is a one-line
        # change here (LoadImageW on the .ico, once it ships).
        return self.user32.LoadIconW(None, 32512)  # IDI_APPLICATION

    def _notify(self, action: int, info: str = "", title: str = ""):
        ctypes, wintypes = self._ctypes, self._wintypes

        class NOTIFYICONDATA(ctypes.Structure):
            _fields_ = [
                ("cbSize", wintypes.DWORD),
                ("hWnd", wintypes.HWND),
                ("uID", wintypes.UINT),
                ("uFlags", wintypes.UINT),
                ("uCallbackMessage", wintypes.UINT),
                ("hIcon", wintypes.HICON),
                ("szTip", wintypes.WCHAR * 128),
                ("dwState", wintypes.DWORD),
                ("dwStateMask", wintypes.DWORD),
                ("szInfo", wintypes.WCHAR * 256),
                ("uTimeout", wintypes.UINT),
                ("szInfoTitle", wintypes.WCHAR * 64),
                ("dwInfoFlags", wintypes.DWORD),
                ("guidItem", ctypes.c_byte * 16),
                ("hBalloonIcon", wintypes.HICON),
            ]

        NIF_MESSAGE, NIF_ICON, NIF_TIP, NIF_INFO = 0x1, 0x2, 0x4, 0x10
        nid = NOTIFYICONDATA()
        nid.cbSize = ctypes.sizeof(nid)
        nid.hWnd = self.hwnd
        nid.uID = 1
        nid.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP
        nid.uCallbackMessage = WM_TRAY
        nid.hIcon = self._tray_icon()
        nid.szTip = "ORA Dot — local AI workspace"
        if info:
            nid.uFlags |= NIF_INFO
            nid.szInfo = info[:255]
            nid.szInfoTitle = title[:63] or APP_NAME
            nid.dwInfoFlags = 0x1  # NIIF_INFO
        self.shell32.Shell_NotifyIconW(action, ctypes.byref(nid))

    def _show_menu(self):
        user32 = self.user32
        MF_STRING, MF_SEPARATOR, MF_CHECKED = 0x0, 0x800, 0x8
        menu = user32.CreatePopupMenu()
        state = load_state(self.directory)
        pinned = bool(state.get("pinned", False))
        self.pinned = pinned
        user32.AppendMenuW(menu, MF_STRING, CMD_OPEN, "Open Dot")
        user32.AppendMenuW(menu, MF_STRING, CMD_NEW_CHAT, "New chat")
        user32.AppendMenuW(menu, MF_STRING, CMD_VOICE,
                           "Voice — push-to-talk")
        user32.AppendMenuW(menu, MF_STRING | (MF_CHECKED if pinned else 0),
                           CMD_PIN, "Pin Dot window on top")
        user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
        user32.AppendMenuW(menu, MF_STRING, CMD_QUIT, "Quit tray")
        point = self._wintypes.POINT()
        user32.GetCursorPos(ctypes.byref(point))
        user32.SetForegroundWindow(self.hwnd)
        cmd = user32.TrackPopupMenu(
            menu, 0x100 | 0x200, point.x, point.y, 0, self.hwnd, None)
        user32.DestroyMenu(menu)
        if cmd:
            self._on_command(cmd)

    # -- Hotkeys ------------------------------------------------------------
    def _register_hotkeys(self):
        """(Re-)register summon + PTT from the server-stored settings.
        A hotkey that fails to register (already taken by another app)
        is reported once via balloon — the other one keeps working."""
        for hid, field in ((HOTKEY_SUMMON_ID, "hotkey"),
                           (HOTKEY_PTT_ID, "ptt_hotkey")):
            if hid in self.registered:
                self.user32.UnregisterHotKey(self.hwnd, hid)
                del self.registered[hid]
        for hid, field in ((HOTKEY_SUMMON_ID, "hotkey"),
                           (HOTKEY_PTT_ID, "ptt_hotkey")):
            raw = str(self.state.get(field, ""))
            try:
                parsed = parse_hotkey(raw)
            except ValueError:
                continue
            mods, vk = win32_hotkey(parsed)
            ok = self.user32.RegisterHotKey(self.hwnd, hid, mods, vk)
            if ok:
                self.registered[hid] = format_hotkey(parsed)
            else:
                self._notify(2,  # NIM_MODIFY
                             f"Hotkey {format_hotkey(parsed)} is already "
                             "used by another app — change it in Dot's "
                             "desktop settings.",
                             "ORA Dot hotkey")

    def _unregister_hotkeys(self):
        for hid in list(self.registered):
            self.user32.UnregisterHotKey(self.hwnd, hid)
        self.registered.clear()

    # -- Window pin ---------------------------------------------------------
    def _find_dot_window(self):
        """Handle of the visible browser window titled 'ORA Dot', or
        None when Dot is not open in a browser window right now."""
        ctypes, wintypes = self._ctypes, self._wintypes
        user32 = self.user32
        found: list[int] = []
        EnumProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND,
                                      wintypes.LPARAM)

        def enum(hwnd, _):
            if not user32.IsWindowVisible(hwnd):
                return True
            buf = ctypes.create_unicode_buffer(512)
            user32.GetWindowTextW(hwnd, buf, 512)
            if "ora dot" in buf.value.lower():
                found.append(hwnd)
                return False
            return True

        user32.EnumWindows(EnumProc(enum), 0)
        return found[0] if found else None

    def _apply_pin(self):
        """Set or clear TOPMOST on the Dot browser window. Silently
        a no-op when Dot is not open — the hotkey opens it."""
        hwnd = self._find_dot_window()
        if not hwnd:
            return
        HWND_TOPMOST, HWND_NOTOPMOST = -1, -2
        SWP_NOMOVE, SWP_NOSIZE = 0x2, 0x1
        where = HWND_TOPMOST if self.pinned else HWND_NOTOPMOST
        self.user32.SetWindowPos(hwnd, where, 0, 0, 0, 0,
                                 SWP_NOMOVE | SWP_NOSIZE)

    # -- Poll ---------------------------------------------------------------
    def _poll(self):
        """Every POLL_SECONDS: server still up? settings changed?
        heartbeat so the web UI knows the tray is alive."""
        if not server_is_up(self.base_url, self.token):
            self.health_failures += 1
            if self.health_failures >= MAX_HEALTH_FAILURES:
                self._quit()
            return
        self.health_failures = 0
        # The token can appear after first setup — re-read it.
        self.token = read_desktop_token(self.directory) or self.token
        fresh = load_state(self.directory)
        if (fresh.get("hotkey") != self.state.get("hotkey")
                or fresh.get("ptt_hotkey") != self.state.get("ptt_hotkey")):
            self.state = fresh
            self._register_hotkeys()
        else:
            self.state = fresh
        self.pinned = bool(fresh.get("pinned", False))
        self._apply_pin()
        _request(self.base_url, "/api/desktop/heartbeat", self.token,
                 method="POST",
                 body={"hotkey": self.registered.get(HOTKEY_SUMMON_ID, ""),
                       "ptt_hotkey": self.registered.get(HOTKEY_PTT_ID, "")})

    # -- Messages -------------------------------------------------------------
    def _on_command(self, cmd: int):
        if cmd == CMD_OPEN:
            open_dot(self.base_url)
        elif cmd == CMD_NEW_CHAT:
            open_dot(self.base_url, "?new=1")
        elif cmd == CMD_VOICE:
            open_dot(self.base_url, "?voice=1")
        elif cmd == CMD_PIN:
            self.pinned = not self.pinned
            _request(self.base_url, "/api/desktop/pin", self.token,
                     method="POST", body={"pinned": self.pinned})
            self._apply_pin()
        elif cmd == CMD_QUIT:
            self._quit()

    def _on_message(self, hwnd, msg, wparam, lparam):
        if msg == WM_TRAY and lparam == 0x0205:  # WM_RBUTTONUP
            self._show_menu()
            return 0
        if msg == WM_TRAY and lparam == 0x0203:  # WM_LBUTTONDBLCLK
            open_dot(self.base_url)
            return 0
        if msg == WM_HOTKEY_MSG:
            if wparam == HOTKEY_SUMMON_ID:
                open_dot(self.base_url)
            elif wparam == HOTKEY_PTT_ID:
                open_dot(self.base_url, "?voice=1")
            return 0
        if msg == WM_TIMER_MSG:
            self._poll()
            return 0
        if msg == WM_COMMAND_MSG:
            self._on_command(wparam & 0xFFFF)
            return 0
        if msg == 0x0002:  # WM_DESTROY
            self.user32.PostQuitMessage(0)
            return 0
        return self.user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    def _quit(self):
        self._unregister_hotkeys()
        self._notify(2, "", "")  # NIM_DELETE = 2
        if self.hwnd:
            self.user32.DestroyWindow(self.hwnd)

    def run(self) -> int:
        """Single-instance, tray up, hotkeys on, message loop until
        the server goes away or the user quits from the menu."""
        self._load()
        # Single instance: a second launch just exits — the first
        # companion already owns the hotkeys and the tray.
        mutex = self.kernel32.CreateMutexW(None, True, MUTEX_NAME)
        if self.kernel32.GetLastError() == 183:  # ERROR_ALREADY_EXISTS
            return 0
        self._mutex = mutex
        if not server_is_up(self.base_url, self.token):
            print("ORA Dot server is not answering — start ORA Dot "
                  "first, then the tray companion.")
            return 1
        self._create_window()
        self._notify(0, "", "")  # NIM_ADD = 0
        self._register_hotkeys()
        self._apply_pin()
        state = load_state(self.directory)
        self._notify(2,  # NIM_MODIFY — welcome balloon, once
                     f"ORA Dot is in the tray. "
                     f"{state['hotkey']} summons it from anywhere.",
                     APP_NAME)
        self.user32.SetTimer(self.hwnd, 1, POLL_SECONDS * 1000, None)
        msg = self._wintypes.MSG()
        while self.user32.GetMessageW(self._ctypes.byref(msg), None, 0, 0):
            self.user32.TranslateMessage(self._ctypes.byref(msg))
            self.user32.DispatchMessageW(self._ctypes.byref(msg))
        return 0


def main(argv: list[str]) -> int:
    if "--version" in argv:
        print(f"ora-dot-companion {app_version()}")
        return 0
    if os.name != "nt" and "--check" not in argv:
        print("dot_companion runs on Windows only — on this computer "
              "use the web app at http://127.0.0.1:8898")
        return 2
    directory = data_dir()
    base_url = BASE_URL
    for a in argv:
        if a.startswith("--data-dir="):
            directory = Path(a.split("=", 1)[1])
        elif a.startswith("--base-url="):
            base_url = a.split("=", 1)[1].strip() or BASE_URL
    if "--check" in argv:
        ok, problems = check_config(directory)
        if ok:
            state = load_state(directory)
            print(f"companion check ok: hotkey {state['hotkey']}, "
                  f"ptt {state['ptt_hotkey']}, token file present")
            return 0
        for p in problems:
            print(f"companion check: {p}")
        return 1
    if os.name != "nt":
        print("dot_companion runs on Windows only")
        return 2
    return Companion(base_url=base_url, directory=directory).run()


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
