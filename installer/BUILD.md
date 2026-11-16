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
