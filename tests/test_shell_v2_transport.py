"""Shell V2 pack v2.1 — Lane A: S0 baseline + S1 transport fixtures.

Fixtures 16 (wrapper-boot-5.1), 1 (quoting-trap), 15 (native-fail),
2 (unicode-output), 3 (encoding-trap). VM par PowerShell nahi hota,
isliye transport construction exact verify hota hai: EncodedCommand
decode karke wrapper + user command byte-exact milna chahiye.
"""

import base64
import os
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import shell_run


def _decoded(argv):
    assert "-EncodedCommand" in argv, argv
    b64 = argv[argv.index("-EncodedCommand") + 1]
    return base64.b64decode(b64).decode("utf-16-le")


# Fixture 16 — wrapper-boot-5.1: wrapper khud 5.1-safe ho
def test_fixture16_wrapper_boot_51_safe():
    argv = shell_run.build_argv("1+1", "powershell")
    assert argv[1:4] == ["-NoLogo", "-NoProfile", "-NonInteractive"]
    script = _decoded(argv)
    assert "if ($PSStyle)" in script          # PS7-only, guarded
    assert "$ErrorActionPreference='Stop'" in script
    assert "[Console]::Error.WriteLine" in script
    assert "1+1" in script
    # encoding setup try/catch me (redirected stdout par throw class)
    assert "try { [Console]::OutputEncoding" in script


# Fixture 1 — quoting-trap: $_, $var, backtick, quotes, spaces survive
def test_fixture1_quoting_trap_survives():
    cmd = ("Get-Content 'C:\\Users\\tejis\\my folder\\api.js' | "
           "ForEach-Object { $_.LineNumber.ToString() + ': ' + "
           "$_.Line.Trim() }")
    script = _decoded(shell_run.build_argv(cmd, "powershell"))
    assert cmd in script
    cmd2 = '$x = "a `n b"; Write-Output $x'
    assert cmd2 in _decoded(shell_run.build_argv(cmd2, "powershell"))


# Fixture 15 — native-fail: $LASTEXITCODE propagate, fake success banned
def test_fixture15_native_fail_propagates():
    script = _decoded(shell_run.build_argv("git status", "powershell"))
    assert "if ($null -ne $LASTEXITCODE) { exit $LASTEXITCODE }" in script
    assert "try { git status }" in script


def test_fixture15_run_ok_false_on_nonzero(tmp_path):
    settings = SimpleNamespace(workdir=str(tmp_path),
                               data_dir=str(tmp_path / "data"),
                               tool_timeout_seconds=10)
    (tmp_path / "data").mkdir()
    r = shell_run.run(settings, "exit 3", shell="bash")
    assert r["ok"] is False and r["returncode"] == 3


# Fixture 2 — unicode: Hindi byte-exact transport me
def test_fixture2_unicode_byte_exact():
    cmd = "Write-Output 'नमस्ते Dot, तुम कैसे हो'"
    script = _decoded(shell_run.build_argv(cmd, "powershell"))
    assert cmd in script


# Fixture 3 — encoding-trap: UTF-8 lock user command se PEHLE
def test_fixture3_utf8_lock_before_command():
    cmd = "'x' | Out-File out.txt"
    script = _decoded(shell_run.build_argv(cmd, "powershell"))
    assert script.index("[Text.Encoding]::UTF8") < script.index(cmd)
    assert "$OutputEncoding=[Console]::OutputEncoding" in script


# C4 — base64 sirf transport; guard/card text plaintext
def test_c4_guard_text_plaintext_no_base64():
    text = shell_run.guard_text({"command": "Get-ChildItem $_",
                                 "shell": "powershell"})
    assert "Get-ChildItem $_" in text
    assert "EncodedCommand" not in text


# C1 — detection log-only, preference 5.1 primary
def test_c1_detection_matrix_and_preference():
    m = shell_run.detection_matrix()
    assert set(m["found"]) == {"pwsh", "powershell", "cmd"}
    assert m["preference"] == "powershell"
    argv = shell_run.build_argv("Get-Date", "powershell")
    if os.name == "nt":
        assert argv[0] == "powershell"  # pwsh opt-in bina nahi


# Long script — temp .ps1 UTF-8 BOM + scoped Bypass + delete-after
def test_long_script_temp_bom_scoped_bypass(tmp_path):
    cmd = "Write-Output 'नमस्ते'\n" + "# pad\n" * 2000
    plan = shell_run.transport_plan(cmd, "powershell",
                                    temp_dir=tmp_path)
    assert "-File" in plan["argv"]
    assert plan["argv"][plan["argv"].index("-ExecutionPolicy") + 1] \
        == "Bypass"
    raw = Path(plan["cleanup"]).read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf")  # UTF-8 BOM
    assert "नमस्ते" in raw.decode("utf-8-sig")
    plan["dispose"]()
    assert not Path(plan["cleanup"]).exists()


def test_short_script_no_bypass_flag():
    plan = shell_run.transport_plan("Get-Date", "powershell")
    assert "-ExecutionPolicy" not in plan["argv"]
    assert plan["cleanup"] is None


# ANSI strip capture par
def test_ansi_stripped_from_capture():
    cap = shell_run._Capture()
    cap.feed("\x1b[31mred\x1b[0m plain")
    text, _ = cap.render()
    assert text == "red plain"
