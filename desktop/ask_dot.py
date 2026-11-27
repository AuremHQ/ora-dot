"""Ask Dot — Explorer right-click handler + dot:// protocol handler.

Installed by the Windows installer (installer/ora-dot.nsi registers
both, per-user, no admin):

* Explorer: right-click a file/folder -> "Ask Dot" runs
  ``pythonw.exe desktop\\ask_dot.py "%1"``.
* Protocol: a ``dot://ask?text=...`` link runs
  ``pythonw.exe desktop\\ask_dot.py "%1"`` with the URL as the argument.

What it does, in order:

1. Works out the question: a ``dot://`` URL gives its text; a file
   or folder path becomes "Ask Dot about this file: <path>".
2. Makes sure the Dot server is answering (GET /api/health — a 401
   counts as up, same as the launcher: the token gate proves the
   server is listening). If it is down, starts launch-ora-dot.bat
   and waits up to 4 minutes, like the launcher does.
3. Opens the browser at ``http://127.0.0.1:8898/?ask=...``. The web
   app only PREFILLS the composer — nothing is sent until the user
   presses Send, and no approval gate is bypassed: asking is not an
   action.

Standard library only. ``--dry-run`` prints the URL instead of
opening it (used by the PC test plan and the VM test suite).
``--base-url`` overrides the server address for testing.
"""

import os
import sys
import time
import urllib.request
import urllib.error
from pathlib import Path

# Layout: <install>/desktop/ask_dot.py, backend at <install>/backend.
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot.desktop import (  # noqa: E402
    MAX_ASK_CHARS,
    ask_text_for_path,
    build_ask_url,
    parse_dot_url,
)

DEFAULT_BASE_URL = "http://127.0.0.1:8898"
HEALTH_PATH = "/api/health"
WAIT_SECONDS = 240


def question_from_arg(arg: str) -> str | None:
    """The question for one handler argument, or None when the
    argument is neither a dot:// link nor a usable path."""
    arg = (arg or "").strip().strip('"')
    if not arg:
        return None
    if arg.lower().startswith("dot://"):
        return parse_dot_url(arg)
    return ask_text_for_path(arg)


def server_is_up(base_url: str, timeout: float = 5.0) -> bool:
    """True when the server answers /api/health at all — 200 or 401.
    401 means the P0 token gate is up, which still proves the server
    is listening (same rule as launch-ora-dot.bat)."""
    try:
        req = urllib.request.Request(base_url.rstrip("/") + HEALTH_PATH,
                                     method="GET")
        urllib.request.urlopen(req, timeout=timeout)
        return True
    except urllib.error.HTTPError as e:
        return e.code in (200, 401)
    except (urllib.error.URLError, OSError, ValueError):
        return False


def wait_for_server(base_url: str, wait_seconds: int = WAIT_SECONDS,
                    poll: float = 5.0) -> bool:
    deadline = time.monotonic() + wait_seconds
    while time.monotonic() < deadline:
        if server_is_up(base_url):
            return True
        time.sleep(poll)
    return server_is_up(base_url)


def start_launcher() -> bool:
    """Start launch-ora-dot.bat (sibling of this desktop/ folder).
    Windows only — on any other OS there is nothing to start."""
    if os.name != "nt":
        return False
    launcher = Path(__file__).resolve().parents[1] / "launch-ora-dot.bat"
    if not launcher.is_file():
        return False
    try:
        os.startfile(str(launcher))  # noqa: S606 — local launcher, fixed path
        return True
    except OSError:
        return False


def open_url(url: str) -> None:
    if os.name == "nt":
        os.startfile(url)  # noqa: S606 — loopback Dot URL, built above
    else:
        import webbrowser
        webbrowser.open(url)


def main(argv: list[str]) -> int:
    args = [a for a in argv if not a.startswith("--")]
    dry_run = "--dry-run" in argv
    base_url = DEFAULT_BASE_URL
    for a in argv:
        if a.startswith("--base-url="):
            base_url = a.split("=", 1)[1].strip() or DEFAULT_BASE_URL
    if len(args) != 1:
        print("usage: ask_dot.py [--dry-run] [--base-url=URL] "
              "<file-path | dot://ask?text=...>")
        return 2
    question = question_from_arg(args[0])
    if not question:
        print("Ask Dot: that link is not a dot://ask link — nothing opened.")
        return 2
    if len(question) > MAX_ASK_CHARS:
        print(f"Ask Dot: the text was shortened to {MAX_ASK_CHARS} "
              "characters (Windows links cannot carry more).")
        question = question[:MAX_ASK_CHARS]
    url = build_ask_url(base_url, question)
    if dry_run:
        print(url)
        return 0
    if not server_is_up(base_url):
        print("ORA Dot is not running — starting it, then opening Ask Dot...")
        if not start_launcher():
            print("Could not start ORA Dot. Run it from the desktop "
                  "shortcut, then try again.")
            return 1
        if not wait_for_server(base_url):
            print("ORA Dot did not start within 4 minutes. Check the "
                  "ORA dot window for an error, then try again.")
            return 1
    open_url(url)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
