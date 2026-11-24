"""GUI control — Dot's hands on the Windows desktop (computer use).

Precise mouse and keyboard control: move the cursor, click,
double-click, scroll, type text, press key combinations. Every action
is a gated tool call (see gates.py): it only ever runs after the user
approved the exact action, or inside an approved scheduled task.

Two backends:
- "windows": the real one, via ctypes + user32 (SetCursorPos,
  mouse_event, SendInput). Only on Windows.
- "recorder": everywhere else (tests, this Linux VM). It records the
  intended actions in memory and reports them, without moving any
  real cursor — there is no Windows desktop here. The recorder is
  honest about what it is: tests prove the GATE with it, and the
  Windows backend is proven by its own tests on a real PC.

The module never imports windll on a non-Windows platform, so
importing it on Linux is safe.
"""

import sys
import time

BACKEND = "windows" if sys.platform.startswith("win") else "recorder"

# The recorder's log: every intended action, in order. Tests read it
# to prove an action did (or did not) fire.
RECORDED: list[dict] = []


def _record(action: str, **kw) -> dict:
    entry = {"action": action, **kw}
    RECORDED.append(entry)
    return {"ok": True, "backend": BACKEND, "recorded": entry}


if BACKEND == "windows":
    import ctypes

    _user32 = ctypes.windll.user32
    _MOUSEEVENTF_LEFTDOWN = 0x0002
    _MOUSEEVENTF_LEFTUP = 0x0004
    _MOUSEEVENTF_RIGHTDOWN = 0x0008
    _MOUSEEVENTF_RIGHTUP = 0x0010
    _MOUSEEVENTF_WHEEL = 0x0800
    _KEYEVENTF_KEYUP = 0x0002

    _VK = {
        "ctrl": 0x11, "alt": 0x12, "shift": 0x10, "win": 0x5B,
        "enter": 0x0D, "tab": 0x09, "esc": 0x1B, "escape": 0x1B,
        "space": 0x20, "backspace": 0x08, "delete": 0x2E,
        "up": 0x26, "down": 0x28, "left": 0x25, "right": 0x27,
        "home": 0x24, "end": 0x23, "pageup": 0x21, "pagedown": 0x22,
    }

    def _vk(name: str) -> int:
        key = name.strip().lower()
        if len(key) == 1:
            return ord(key.upper())
        if key.startswith("f") and key[1:].isdigit() and 1 <= int(key[1:]) <= 24:
            return 0x6F + int(key[1:])  # VK_F1..VK_F24
        if key in _VK:
            return _VK[key]
        raise ValueError(f"unknown key: {name!r}")

    def get_position() -> dict:
        # POINT struct: two LONGs.
        buf = ctypes.create_string_buffer(8)
        if not _user32.GetCursorPos(ctypes.byref(buf)):
            return {"ok": False, "error": "could not read cursor position"}
        import struct
        x, y = struct.unpack("ll", buf.raw)
        return {"ok": True, "x": x, "y": y, "backend": BACKEND}

    def move(x: int, y: int) -> dict:
        if not _user32.SetCursorPos(int(x), int(y)):
            return {"ok": False, "error": f"could not move to ({x}, {y})"}
        return {"ok": True, "x": int(x), "y": int(y), "backend": BACKEND}

    def _click_at(x: int, y: int, button: str = "left") -> dict:
        r = move(x, y)
        if not r.get("ok"):
            return r
        down, up = (_MOUSEEVENTF_LEFTDOWN, _MOUSEEVENTF_LEFTUP)
        if button == "right":
            down, up = (_MOUSEEVENTF_RIGHTDOWN, _MOUSEEVENTF_RIGHTUP)
        _user32.mouse_event(down, 0, 0, 0, 0)
        _user32.mouse_event(up, 0, 0, 0, 0)
        return {"ok": True, "x": int(x), "y": int(y), "button": button,
                "backend": BACKEND}

    def click(x: int, y: int, button: str = "left") -> dict:
        return _click_at(x, y, button)

    def double_click(x: int, y: int, button: str = "left") -> dict:
        r = _click_at(x, y, button)
        if not r.get("ok"):
            return r
        time.sleep(0.05)
        return _click_at(x, y, button)

    def scroll(dx: int = 0, dy: int = 0) -> dict:
        if dy:
            _user32.mouse_event(_MOUSEEVENTF_WHEEL, 0, 0, int(dy) * 120, 0)
        return {"ok": True, "dx": int(dx), "dy": int(dy), "backend": BACKEND}

    def type_text(text: str) -> dict:
        # SendInput with KEYEVENTF_UNICODE, one character at a time.
        import ctypes.wintypes as wt

        class KEYBDINPUT(ctypes.Structure):
            _fields_ = [("wVk", wt.WORD), ("wScan", wt.WORD),
                        ("dwFlags", wt.DWORD), ("time", wt.DWORD),
                        ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong))]

        class INPUT(ctypes.Structure):
            _fields_ = [("type", wt.DWORD), ("ki", KEYBDINPUT)]

        KEYEVENTF_UNICODE = 0x0004
        for ch in str(text):
            for flags in (KEYEVENTF_UNICODE, KEYEVENTF_UNICODE | _KEYEVENTF_KEYUP):
                ki = KEYBDINPUT(0, ord(ch), flags, 0, None)
                inp = INPUT(0, ki)
                _user32.SendInput(1, ctypes.byref(inp),
                                  ctypes.sizeof(INPUT))
        return {"ok": True, "chars": len(str(text)), "backend": BACKEND}

    def press_keys(keys: str) -> dict:
        names = [k.strip() for k in str(keys).split("+") if k.strip()]
        if not names:
            return {"ok": False, "error": "no keys given"}
        try:
            codes = [_vk(k) for k in names]
        except ValueError as e:
            return {"ok": False, "error": str(e)}
        for code in codes:
            _user32.keybd_event(code, 0, 0, 0)
        for code in reversed(codes):
            _user32.keybd_event(code, 0, _KEYEVENTF_KEYUP, 0)
        return {"ok": True, "keys": keys, "backend": BACKEND}

else:
    # Recorder backend (tests, Linux): no real cursor exists here.

    def get_position() -> dict:
        return {"ok": True, "x": 0, "y": 0, "backend": BACKEND,
                "note": "recorder backend — no real cursor on this platform"}

    def move(x: int, y: int) -> dict:
        return _record("move", x=int(x), y=int(y))

    def click(x: int, y: int, button: str = "left") -> dict:
        return _record("click", x=int(x), y=int(y), button=button)

    def double_click(x: int, y: int, button: str = "left") -> dict:
        return _record("double_click", x=int(x), y=int(y), button=button)

    def scroll(dx: int = 0, dy: int = 0) -> dict:
        return _record("scroll", dx=int(dx), dy=int(dy))

    def type_text(text: str) -> dict:
        return _record("type", chars=len(str(text)), text=str(text)[:200])

    def press_keys(keys: str) -> dict:
        return _record("keys", keys=str(keys))
