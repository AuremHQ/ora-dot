"""Dec 18 screenshot (approval #151/#152): model ne semicolon chain
chalayi — `py -3 --version; node --version; ...` — aur wo cmd.exe me
gayi, jahan `;` separator nahi hai: pehle command ko `--version;`
argument mila, "Unknown option: --version;" error user ko dikha.

Root cause: normalize_windows_command sirf tab PowerShell route karta
tha jab koi segment Unix-translate ho ya PowerShell syntax dikhe.
Plain exe chain me dono nahi hote, isliye shell auto (cmd) reh gaya.

Fix ka rule: quotes ke BAHAR ka `;` PowerShell/bash separator hai —
aisi chain Windows par PowerShell jayegi. Quotes ke ANDAR ka `;`
(python -c "a;b") chain nahi hai, command bilkul untouched rahegi.
"""

import base64
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import shell_run

SCREENSHOT_CMD = ("py -3 --version; node --version; php --version; "
                  "where.exe python; where.exe node")


def _norm(command, shell="auto", windows=True):
    return shell_run.normalize_windows_command(command, shell,
                                               windows=windows)


def test_screenshot_semicolon_chain_routes_to_powershell():
    r = _norm(SCREENSHOT_CMD)
    assert r["ok"] is True
    assert r["shell"] == "powershell", r
    assert r["changed"] is True, r
    # Har step alag, kisi argument ke peeche `;` chipka nahi.
    assert r["command"] == SCREENSHOT_CMD
    for step in r["command"].split("; "):
        assert not step.endswith(";"), step


def test_screenshot_chain_build_argv_is_powershell_not_cmd_string():
    r = _norm(SCREENSHOT_CMD)
    argv = shell_run.build_argv(r["command"], r["shell"])
    assert isinstance(argv, list), argv
    assert argv[0] in ("powershell", "pwsh"), argv
    script = base64.b64decode(argv[-1]).decode("utf-16-le")
    for step in ("py -3 --version", "node --version", "php --version",
                 "where.exe python", "where.exe node"):
        assert step in script, script


def test_quoted_semicolon_is_not_a_chain():
    for cmd in ('python -c "a;b"', "python -c 'a;b'",
                'python -c "import sys; print(sys.version)"'):
        r = _norm(cmd)
        assert r == {"ok": True, "command": cmd, "shell": "auto",
                     "changed": False}, (cmd, r)


def test_quoted_semicolon_inside_real_chain_stays_intact():
    cmd = 'python -c "a;b"; node --version'
    r = _norm(cmd)
    assert r["ok"] is True and r["shell"] == "powershell", r
    assert r["command"] == cmd, r


def test_single_command_unchanged():
    for cmd in ("node --version", "echo %PATH%", "where.exe python"):
        r = _norm(cmd)
        assert r == {"ok": True, "command": cmd, "shell": "auto",
                     "changed": False}, (cmd, r)


def test_trailing_semicolon_does_not_stick_to_argument():
    r = _norm("node --version;")
    assert r["ok"] is True and r["shell"] == "powershell", r
    assert r["command"] == "node --version", r


def test_and_chain_unchanged_plain_and_translated():
    # Plain && chain cmd bhi samajhta hai — jaisi hai waisi.
    cmd = "git status && git log --oneline -1"
    r = _norm(cmd)
    assert r == {"ok": True, "command": cmd, "shell": "auto",
                 "changed": False}, r
    # Translated && chain ka purana PowerShell $? wala matlab barkarar.
    r = _norm("ls && head -5")
    assert r["ok"] is True and r["shell"] == "powershell", r
    assert "Get-ChildItem" in r["command"], r
    assert "if ($__dot_ok)" in r["command"], r
    assert "Select-Object -First 5" in r["command"], r


def test_explicit_cmd_semicolon_chain_reroutes_bash_untouched():
    # cmd.exe `;` parse hi nahi kar sakta — PS syntax wale purane
    # reroute jaisa hi faisla. Explicit bash model ki marzi hai.
    r = _norm(SCREENSHOT_CMD, shell="cmd")
    assert r["ok"] is True and r["shell"] == "powershell", r
    r = _norm(SCREENSHOT_CMD, shell="bash")
    assert r["command"] == SCREENSHOT_CMD and r["shell"] == "bash", r
    assert r["changed"] is False, r


def test_semicolon_chain_non_windows_untouched():
    r = _norm(SCREENSHOT_CMD, windows=False)
    assert r == {"ok": True, "command": SCREENSHOT_CMD,
                 "shell": "auto", "changed": False}, r
