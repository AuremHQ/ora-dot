# Building the ORA dot Windows installer

The installer is a real Windows `.exe` (NSIS 3). It installs ORA dot
for one user, no admin needed, into `%LOCALAPPDATA%\ORA dot`.

## What the installer does on the user's PC

1. Checks for Python 3.12+; downloads and installs it per-user if
   missing (python.org, quiet install).
2. Checks for Ollama; downloads and installs it if missing
   (ollama.com).
3. Copies the app, creates a Python venv, installs the dependencies
   (`requirements.txt`), installs Chromium for the browser worker.
4. Desktop + Start Menu shortcuts to `launch-ora-dot.bat`.
5. First launch: the launcher starts Ollama, pulls the default model
   `qwen3:8b` (~5 GB, once only), starts the server on
   `http://127.0.0.1:8898`, and opens the browser. The first run shows
   the owner setup screen.

The model download happens on first launch, not during install, so
the installer itself stays small.

## Desktop shell — global hotkey, tray, Ask Dot (v2 lane D)

Dot is a web app served on loopback, not a native shell — there is
no Electron/Tauri to rebuild. The desktop habits therefore live in a
small standard-library-only companion (`desktop/dot_companion.py`,
started by `launch-ora-dot.bat` once the server answers) plus in-app
pieces (Ctrl/Cmd+K command palette, Alt+N / Alt+V / Ctrl+K shortcuts,
`?ask=` / `?voice=1` / `?new=1` deep links):

- **Global hotkey**: Alt+Space summons Dot from anywhere on the PC
  (G36, Part E Week 4 — native Win32 RegisterHotKey, the same chord
  PowerToys Run uses; a web shortcut is not a global hotkey).
  Ctrl+Alt+V opens Dot on the Voice pane and starts push-to-talk
  through the existing browser speech path (no new recording).
  Both are changeable in `GET/PUT /api/desktop/settings` and stored
  in `<data_dir>/desktop-state.json`. A hotkey another app already
  owns is reported once via tray balloon instead of failing
  silently. Trade-off to know: Alt+Space takes over the system-menu
  chord while the companion runs; change the hotkey in settings if
  that bothers you.
- **Tray icon**: right-click menu — Open Dot, New chat, Voice,
  Pin window on top, Quit tray. Double-click opens Dot. The
  companion stops itself when the server goes away.
- **Always-on-top pin**: the Pin button in the header (or the tray
  menu) stores the state server-side; the companion applies TOPMOST
  to the browser window titled "ORA Dot". Without the companion the
  button says so plainly instead of pretending it works.
- **Right-click "Ask Dot"**: the installer registers, per-user,
  a `dot://ask?text=...` protocol and Explorer context menus for
  files and folders. The handler (`desktop/ask_dot.py`) starts the
  server if needed and opens `/?ask=...` — the composer is only
  PREFILLED, nothing is sent until the user presses Send.
- **What this is NOT**: the companion never sends a message,
  approves anything, or acts on its own. Taskbar *progress* is not
  implemented — a browser tab has no taskbar progress to drive;
  that needs a real desktop shell, which is a decision for Teji
  (see `hotkey-tray/REPORT.md`), not a quiet guess.

## Test the desktop shell on Windows

1. Install from `ORADotSetup.exe` and launch Dot once (owner setup).
2. Check the tray: the ORA Dot icon is there; right-click shows the
   menu. Run `pythonw desktop\dot_companion.py --check` in the
   install folder — it must print `companion check ok`.
3. Press Alt+Space from another app (e.g. Notepad) — the browser
   comes forward on Dot. If PowerToys Run (or another app) already
   owns Alt+Space, the companion says so in a tray balloon — change
   the hotkey in `PUT /api/desktop/settings` and it re-registers.
   Press Ctrl+Alt+V — Dot opens on Voice and starts listening
   (allow the mic when the browser asks; if the browser refuses
   without a click, the pane says so and the Hold-to-talk button is
   the fallback).
4. Click Pin in Dot's header — the browser window stays on top of
   other windows. Click again to unpin.
5. In Explorer, right-click a `.txt` file → "Ask Dot" — Dot opens
   with "Ask Dot about this file: …" prefilled in the composer
   (not sent). Same for a folder. Run `dot://ask?text=hello` from
   Win+R — Dot opens with "hello" prefilled.
6. Quit Dot (close the server window) — the tray icon disappears
   within ~30 seconds.
7. Uninstall from Settings → Apps — the tray icon, the `dot://`
   protocol, and the Ask Dot menus are all gone.

## Build on this VM (Linux)

```bash
# once: sudo apt-get install nsis
./installer/build-installer.sh
# -> installer/ORADotSetup.exe
```

`makensis` (Linux NSIS) compiles a real Windows installer. The `.exe`
cannot be *run* on the VM — it is verified by compiling cleanly and by
the installer test suite (`tests/test_installer.py`).

## Build on a Windows PC

```powershell
.\installer\build-installer.ps1
# -> installer\ORADotSetup.exe
```

Needs Python 3.12+ on PATH. The script downloads portable NSIS if
`makensis` is not already installed.

## Before building

- The frontend must be built: `cd frontend && npm run build`
  (`package.py` fails loudly if `frontend/dist/index.html` is missing).
- `installer/package.py` assembles the payload into
  `installer/staging/ora-dot/` and writes `manifest.json` (SHA-256 of
  every shipped file). The installer ships exactly that tree — no user
  data, no `.venv`, no `__pycache__`, no secrets.

## Test the installer on Windows

1. Copy `ORADotSetup.exe` to a Windows PC (a clean one if possible).
2. Double-click it, accept the defaults.
3. Tick "Run ORA dot now" on the last page — or double-click the
   desktop shortcut.
4. First run downloads the model (~5 GB), then the browser opens at
   `http://127.0.0.1:8898` with the owner setup screen.
5. Uninstall from Settings → Apps, or run `Uninstall.exe` in the
   install folder. It asks before deleting your data.
