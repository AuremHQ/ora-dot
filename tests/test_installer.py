"""Tests for Phase 6: the Windows installer.

The installer is NSIS 3, built by installer/package.py (payload) +
makensis (the .exe). What is checked here, on the VM:
  - package.py stages exactly the app — backend, built frontend,
    requirements, launcher — and nothing else (no user data, no venv,
    no __pycache__, no secrets), with a manifest whose hashes match.
  - package.py fails loudly when the built frontend is missing.
  - The .nsi script contains every required install step and its
    version matches the app version.
  - The launcher does the first-run work (Ollama up, model pull,
    server start, browser open).
  - makensis compiles the .nsi into a real ORADotSetup.exe.
The .exe itself cannot be *run* on this VM (it is a Windows program);
running it on a Windows PC is documented in installer/BUILD.md.
"""

import hashlib
import importlib.util
import re
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
INSTALLER_DIR = REPO_ROOT / "installer"
NSI = INSTALLER_DIR / "ora-dot.nsi"
LAUNCHER = INSTALLER_DIR / "launch-ora-dot.bat"


def _load_package_module():
    spec = importlib.util.spec_from_file_location(
        "ora_dot_installer_package", INSTALLER_DIR / "package.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _app_version():
    text = (REPO_ROOT / "backend" / "ora_dot" / "__init__.py").read_text(
        encoding="utf-8"
    )
    return re.search(r'__version__\s*=\s*"([^"]+)"', text).group(1)


def test_package_stages_payload(tmp_path):
    pkg = _load_package_module()
    staging = tmp_path / "ora-dot"
    manifest = pkg.package(staging)

    assert manifest["name"] == "ORA dot"
    assert manifest["version"] == _app_version()
    # The app itself.
    assert (staging / "backend" / "ora_dot" / "main.py").is_file()
    assert (staging / "backend" / "ora_dot" / "skills").is_dir()
    assert (staging / "frontend" / "dist" / "index.html").is_file()
    assert (staging / "requirements.txt").is_file()
    assert (staging / "launch-ora-dot.bat").is_file()
    assert (staging / "watchdog.ps1").is_file()
    assert (staging / "manifest.json").is_file()
    # Manifest hashes match the files on disk.
    listed = {f["path"]: f for f in manifest["files"]}
    assert len(listed) == len(manifest["files"])  # no duplicate paths
    for rel, entry in listed.items():
        data = (staging / rel).read_bytes()
        assert hashlib.sha256(data).hexdigest() == entry["sha256"]
        assert len(data) == entry["bytes"]
    assert manifest["total_bytes"] == sum(f["bytes"] for f in manifest["files"])
    assert manifest["total_bytes"] > 0


def test_package_excludes_state_and_secrets(tmp_path):
    pkg = _load_package_module()
    staging = tmp_path / "ora-dot"
    pkg.package(staging)
    staged = [p.relative_to(staging).as_posix() for p in staging.rglob("*")
              if p.is_file()]
    assert not any("__pycache__" in p for p in staged)
    assert not any(p.startswith("data/") for p in staged)
    assert not any(p.endswith(".sqlite3") for p in staged)
    assert not any(p.endswith(".env") for p in staged)
    assert not any(p.endswith((".pem", ".key")) for p in staged)
    assert not any(".venv" in p for p in staged)
    assert not any("node_modules" in p for p in staged)


def test_package_fails_without_frontend(tmp_path):
    pkg = _load_package_module()
    fake_repo = tmp_path / "repo"
    (fake_repo / "backend" / "ora_dot").mkdir(parents=True)
    (fake_repo / "backend" / "ora_dot" / "__init__.py").write_text(
        '__version__ = "0.1.0"\n', encoding="utf-8"
    )
    (fake_repo / "frontend").mkdir()
    # No frontend/dist/index.html — the packager must refuse.
    pkg.REPO_ROOT = fake_repo
    with pytest.raises(SystemExit, match="frontend/dist"):
        pkg.package(tmp_path / "staging")


def test_nsi_has_every_required_step():
    text = NSI.read_text(encoding="utf-8")
    # Version matches the app — one source of truth.
    assert f'!define VERSION "{_app_version()}"' in text
    # Python 3.12+ check + download fallback.
    assert "sys.version_info >= (3, 12)" in text
    assert "NSISdl::Download" in text
    assert "python.org" in text
    # Ollama check + download fallback.
    assert "ollama --version" in text
    assert "ollama.com" in text
    # venv + dependencies + browser worker.
    assert "-m venv" in text
    assert "pip install" in text and "requirements.txt" in text
    assert "playwright install chromium" in text
    # Shortcuts, uninstaller, registry entry.
    assert "CreateShortCut" in text
    assert "$DESKTOP" in text and "$SMPROGRAMS" in text
    assert "WriteUninstaller" in text
    assert "CurrentVersion\\Uninstall" in text
    # Per-user install, no admin.
    assert "RequestExecutionLevel user" in text
    assert "$LOCALAPPDATA" in text
    # Uninstall asks before deleting user data.
    assert "Also delete your ORA dot data" in text
    # Ships the staged payload.
    assert "staging/ora-dot" in text


def test_launcher_has_first_run_steps():
    text = LAUNCHER.read_text(encoding="utf-8")
    assert "ollama serve" in text
    assert "ollama pull qwen3:8b" in text
    assert "ora_dot.main" in text
    assert "127.0.0.1:8898" in text
    assert "ORA_DOT_DATA_DIR" in text
    assert "%LOCALAPPDATA%" in text
    assert "venv\\Scripts\\python.exe" in text
    # Data goes to the per-user app-data folder, never the repo.
    assert "ORA dot\\data" in text


def test_launcher_is_crlf_no_bom_balanced_parens():
    # P0b (Nov 23): the shipped launcher could not run under cmd.exe at
    # all — LF-only endings broke the first parenthesised block, and an
    # unbalanced '(' in an echo line left the model-download block
    # unclosed (exit 255, zero output). A UTF-8 BOM also broke @echo off.
    data = LAUNCHER.read_bytes()
    assert not data.startswith(b"\xef\xbb\xbf")  # no UTF-8 BOM
    assert data.count(b"\r\n") > 0  # CRLF endings
    assert b"\n" not in data.replace(b"\r\n", b"")  # no bare LF
    text = data.decode("utf-8")
    assert "(about 5 GB, once only)" not in text  # the unbalanced paren
    assert "downloading the qwen3:8b model, about 5 GB, once only" in text
    for line in text.splitlines():
        stripped = line.lstrip()
        if stripped.startswith("echo "):
            assert line.count("(") == line.count(")"), line


def test_launcher_polls_health_before_opening_browser():
    # P0b (Nov 23): the launcher waited a fixed ~5 s, then opened the
    # browser unconditionally — whether the server was up or not. It
    # must poll the real health endpoint until the server answers, and
    # on timeout print an error and wait instead of opening a dead page.
    text = LAUNCHER.read_text(encoding="utf-8")
    assert "/api/health" in text
    assert "curl" in text
    assert "goto :server_up" in text
    assert "did not start within 4 minutes" in text
    browser_open = 'start "" "http://127.0.0.1:8898"'
    # The browser opens only after the :server_up label is reached...
    assert text.index(":server_up") < text.index(browser_open)
    # ...and the timeout path (error + pause) comes before it too.
    assert text.index("did not start within 4 minutes") < text.index(
        browser_open
    )
    # The old fixed-wait-then-open sequence is gone: no unconditional
    # open follows a bare sleep.
    assert "Give the server a moment to come up, then open it." not in text


def test_nsi_compiles_to_real_exe():
    makensis = shutil.which("makensis")
    if makensis is None:
        pytest.skip("makensis not installed (sudo apt-get install nsis)")
    pkg = _load_package_module()
    pkg.package()  # stage the real payload at installer/staging/ora-dot
    exe = INSTALLER_DIR / "ORADotSetup.exe"
    if exe.exists():
        exe.unlink()
    result = subprocess.run(
        [makensis, str(NSI)],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert exe.is_file()
    assert exe.stat().st_size > 100_000  # a real installer, not a stub
    assert exe.read_bytes()[:2] == b"MZ"  # a Windows PE executable


def test_launcher_detects_already_running_before_start():
    # A1 (P0, Dec 1): the launcher started a second server blindly when
    # Dot was already up (e.g. from a WMI-launched process). It must
    # probe the health endpoint FIRST and attach instead of starting.
    text = LAUNCHER.read_text(encoding="utf-8")
    assert "single_instance probe" in text
    assert "already running" in text
    # The probe happens before the server is started, not after.
    assert text.index("single_instance probe") < text.index('Start-Process')
    # Attach path opens the browser without starting a server. The
    # label definition (start of line) is used, not the `goto` that
    # references it from step 0. (read_text translates CRLF to LF.)
    assert "\n:already_running" in text
    attach = text[text.index("\n:already_running"):]
    assert 'start "" "http://127.0.0.1:8898"' in attach
    assert 'Start-Process' not in attach
    assert "ora_dot.main" not in attach


def test_launcher_refuses_foreign_port_listener():
    # Port 8898 answering with something that is NOT Dot must refuse
    # cleanly — never start a server on top of another program.
    text = LAUNCHER.read_text(encoding="utf-8")
    assert "single_instance probe" in text
    assert "already in use by another program" in text
    assert text.index("already in use by another program") < text.index('Start-Process')


def test_launcher_claims_start_lock_before_start():
    # Two launchers clicked at the same instant both see a free port.
    # The atomic start-lock makes only one the starter; the loser waits
    # for the winner's server, then attaches.
    text = LAUNCHER.read_text(encoding="utf-8")
    assert "single_instance claim" in text
    assert "single_instance release" in text
    assert "Another ORA dot start is already in progress" in text
    assert text.index("single_instance claim") < text.index('Start-Process')
    # The lock is released once the server answers (and on timeout),
    # so a later launch is never blocked by a stale claim.
    assert text.count("single_instance release") >= 2
    # The claim re-probes the port: a Dot that appeared between the
    # first probe and the claim is attached to, a foreign listener
    # is refused — both from the claim branch, not by starting over.
    assert text.count("goto :already_running") >= 2


def test_launcher_main_flow_exits_before_already_running():
    # A1-FIX (R-A1 F1, Medium, Dec 1): the main flow ended with `pause`
    # + `endlocal` and fell straight through into :already_running —
    # every normal fresh start printed the wrong "already running"
    # message, opened the browser a second time, started the companion
    # a second time and waited for a second keypress. cmd.exe executes
    # past a label, so the main flow MUST terminate (exit /b 0 or
    # goto :eof) before the :already_running label. String-presence
    # tests cannot catch this — this test checks the actual order:
    # the last non-blank line before the label must be the terminator,
    # and it must come after the main flow's final endlocal.
    lines = LAUNCHER.read_bytes().decode("utf-8").splitlines()
    label_idx = next(
        i for i, line in enumerate(lines)
        if line.strip() == ":already_running")
    before = [line for line in lines[:label_idx] if line.strip()]
    assert before[-1].strip() in ("exit /b 0", "goto :eof"), (
        "main flow falls through into :already_running: last line "
        f"before the label is {before[-1]!r}, not a terminator")
    endlocal_idx = max(
        i for i, line in enumerate(lines[:label_idx])
        if line.strip() == "endlocal")
    term_idx = next(
        i for i, line in enumerate(lines[:label_idx])
        if line.strip() in ("exit /b 0", "goto :eof"))
    assert term_idx > endlocal_idx


def test_watchdog_keeps_dot_alive():
    # Dec 16 root cause: no watchdog, the "Start ORA Dot" task was
    # one-time only, and the server ran in a minimized console window
    # (start "ORA dot" /min python.exe) - close/crash the window and
    # Dot stayed dead, with no log. PC-proven fix (v2): watchdog.ps1
    # loop task (logon, 10s health poll, 5-min self-revival) + backup
    # task (boot + logon + every 1 minute); crash (no listener) ->
    # pythonw hidden restart + watchdog.log. Slow health with a live
    # listener is NOT killed fast: 12 checks + 270s hang gate (Teji
    # order Dec 16 night; v1 killed on the first failed check).
    watchdog = INSTALLER_DIR / "watchdog.ps1"
    assert watchdog.is_file()
    w = watchdog.read_text(encoding="utf-8")
    # Install-dir relative, never a hardcoded user path.
    assert "$PSScriptRoot" in w
    assert "127.0.0.1:8898/api/health" in w
    assert "-eq 200" in w and "-eq 401" in w
    assert "ORADotWatchdog" in w  # single-instance mutex
    assert "pythonw.exe" in w and "-WindowStyle Hidden" in w
    assert "watchdog.log" in w
    assert "ora_dot.main" in w
    # No PC-local host/public-URL hardcode in the shipped script.
    assert "dot.auremcto.com" not in w
    assert "0.0.0.0" not in w

    # Register logic lives in watchdog.ps1 (-Register/-Unregister);
    # the NSIS installer just runs it via powershell.
    assert "Register-ScheduledTask" in w
    assert "Unregister-ScheduledTask" in w
    assert "ORA Dot Watchdog" in w
    assert "-AtLogOn" in w
    assert "-AtStartup" in w  # boot, before logon (S4U principal)
    assert "LogonType S4U" in w
    assert "-RepetitionInterval (New-TimeSpan -Minutes 1)" in w
    assert "ORA Dot Watchdog Loop" in w
    # Self-revival: loop task repeats every 5 minutes; a live loop is
    # protected by MultipleInstances IgnoreNew, a dead one revives.
    assert "-RepetitionInterval (New-TimeSpan -Minutes 5)" in w
    assert "MultipleInstances IgnoreNew" in w
    assert "-RestartCount 99" in w and "-RestartCount 3" in w
    assert "-WakeToRun" in w
    # Watchdog restart keeps the phone/public link: host/public-URL
    # are read from the launcher bat, never hardcoded here.
    assert "launch-ora-dot.bat" in w
    assert "ORA_DOT_HOST|ORA_DOT_PUBLIC_URL" in w

    nsi = NSI.read_text(encoding="utf-8")
    assert "watchdog.ps1" in nsi
    assert "-Register" in nsi and "-Unregister" in nsi
    assert 'Delete "$INSTDIR\\watchdog.ps1"' in nsi
    assert nsi.index("-Register") < nsi.index("WriteUninstaller")
    assert nsi.index("-Unregister") < nsi.index(
        'RMDir /r "$INSTDIR\\backend"')

    launcher = LAUNCHER.read_text(encoding="utf-8")
    # Server starts hidden via pythonw with logs redirected - closing
    # a window can no longer kill it.
    assert "pythonw.exe" in launcher
    assert "Start-Process" in launcher
    assert "-WindowStyle Hidden" in launcher
    assert "RedirectStandardOutput" in launcher
    assert "server.err.log" in launcher
    assert 'start "ORA dot" /min' not in launcher
    # PC-local host/public-URL block stays out of the shipped launcher.
    assert "ORA_DOT_HOST" not in launcher
    assert "ORA_DOT_PUBLIC_URL" not in launcher


def test_watchdog_slow_health_not_killed_fast():
    # Busy Dot (listener alive, health slow) must survive: kill only
    # after 12 consecutive slow checks AND 300s (5 min) sustained
    # hang. Crash (no listener) restarts immediately, with backoff
    # retry in the loop until health answers 200/401.
    w = (INSTALLER_DIR / "watchdog.ps1").read_text(encoding="utf-8")
    assert "$HangStreakLimit = 12" in w
    assert "$HangMinSeconds = 300" in w
    assert "$hangStreak -lt $HangStreakLimit" in w
    assert "$hangSecs -lt $HangMinSeconds" in w
    assert "Get-DotPid" in w  # listener-alive check before any kill
    assert "Get-NetTCPConnection -LocalPort 8898" in w
    assert "Start-Sleep -Seconds 10" in w  # 10s loop poll
    assert "Start-Sleep -Seconds 3" in w  # one false fail rechecked
    assert "backoff" in w  # absent process: retry, never give up
    # The old kill-happy gate must never come back.
    assert "$hangStreak -lt 6" not in w


def test_watchdog_oneshot_backup_hang_gate():
    # If the loop dies, the 1-minute one-shot backup still must not
    # kill a busy Dot fast, but a 270s sustained hang (same pid, via
    # the hang-state file) does restart it - never stuck forever.
    w = (INSTALLER_DIR / "watchdog.ps1").read_text(encoding="utf-8")
    assert "watchdog-hang-state.txt" in w
    assert "Test-HangExpired" in w
    assert "restart skip" in w
    assert "Global\\ORADotWatchdogLoop" in w
    assert "Global\\ORADotWatchdog" in w
    assert "dot-status.json" in w
    # No shipped-file reference that the installer does not ship.
    assert "dot-tray.ps1" not in w


def test_watchdog_register_handles_pythonw_firewall_block():
    # Dec 17 08:52 EST proof: Windows Firewall Block rules for
    # pythonw.exe made the public/phone link 502 while local health
    # stayed green (127.0.0.1 bypasses inbound rules), so the watchdog
    # saw a healthy Dot and never fixed the real break. Fresh install
    # must handle it: -Register ensures an inbound Allow rule scoped
    # to the venv pythonw.exe + TCP 8898 and removes Block rules for
    # that exact program; -Unregister removes our rule. Firewall
    # changes need admin, installer is user-level: failure is logged
    # and non-fatal (local-only use still works), never a failed
    # install and never a silent skip.
    w = (INSTALLER_DIR / "watchdog.ps1").read_text(encoding="utf-8")
    assert "Ensure-FirewallRule" in w
    assert "New-NetFirewallRule" in w
    assert "ORA Dot (pythonw)" in w
    assert "-LocalPort 8898" in w
    assert "-Protocol TCP" in w
    assert "-Direction Inbound" in w
    # Block rules for our exact venv pythonw are removed, not just
    # outvoted (Block wins over Allow in Windows Firewall).
    assert "Get-NetFirewallRule" in w
    assert "Remove-NetFirewallRule" in w
    assert "-Action Block" in w or "Action -eq 'Block'" in w
    # Register calls it, unregister cleans our rule up.
    assert w.index("Ensure-FirewallRule") < w.index("Register-ScheduledTask")
    assert "Remove-FirewallRule" in w
    # Non-fatal + logged: the ensure body is try/catch with a Log line.
    body = w[w.index("function Ensure-FirewallRule"):]
    body = body[: body.index("\n}\n")]
    assert "try" in body and "catch" in body
    assert "firewall" in body.lower() and "Log" in body
    # No broad rule: never allow all programs / all ports.
    assert "-Program Any" not in w
    assert "-LocalPort Any" not in w


def test_nsi_ollama_check_uses_full_path_fallback():
    # G10 simulation dry-check (Dec 18): on a clean PC without Ollama,
    # InstallOllama installs it per-user, then CheckOllama runs
    # `ollama --version` in the SAME NSIS process. That process still
    # holds the pre-install PATH, so the bare name is not found and
    # the installer aborts with "installed but cannot run it" even
    # though Ollama installed fine. Python already avoids this by
    # using its full per-user path; Ollama must do the same
    # (watchdog.ps1 Ensure-Ollama already uses this exact path).
    text = NSI.read_text(encoding="utf-8")
    assert r"$LOCALAPPDATA\Programs\Ollama\ollama.exe" in text
    check = text[text.index("Function CheckOllama"):]
    check = check[:check.index("FunctionEnd")]
    assert r"Programs\Ollama\ollama.exe" in check
