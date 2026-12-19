"""2026-12-18 23:17 legacy-convert log ke 3 red + repeat loop.

1. $dirs variable path refuse hua, model ko rasta nahi mila.
2. cmd findstr bina search string raw FINDSTR error de gaya.
3. Unix '&' separator par poora command refuse hua.
Saath me recorder.py 3 baar, Get-Content|Select-Object 25 baar —
identical successful repeat par loop guard nahi tha.
"""
from types import SimpleNamespace

from ora_dot import guard, shell_run


def _settings(tmp_path):
    home = tmp_path / "tejis"
    (home / "legacy-convert" / "engine").mkdir(parents=True)
    return SimpleNamespace(workdir=str(home),
                           data_dir=str(tmp_path / "data"),
                           db_path=str(tmp_path / "data" / "ora.sqlite3"))


# -- red 1: $dirs ------------------------------------------------------------

def test_literal_assigned_var_path_is_checked_not_refused(tmp_path):
    s = _settings(tmp_path)
    cmd = (f"$dirs = '{tmp_path}\\tejis\\legacy-convert'; "
           r"Get-ChildItem $dirs\engine")
    assert guard.check_shell(s, cmd) is None


def test_literal_array_foreach_path_is_checked_not_refused(tmp_path):
    s = _settings(tmp_path)
    cmd = (f"$dirs = @('{tmp_path}\\tejis\\legacy-convert', "
           f"'{tmp_path}\\tejis\\legacy-convert\\engine'); "
           r"$dirs | Where-Object { Test-Path $_ }")
    assert guard.check_shell(s, cmd) is None


def test_unknown_var_path_refusal_names_var_and_rewrite(tmp_path):
    s = _settings(tmp_path)
    refusal = guard.check_shell(s, r"Get-ChildItem $dirs\engine")
    assert refusal is not None and not refusal["ok"]
    assert "$dirs" in refusal["error"]
    assert "full" in refusal["error"].lower()


def test_literal_var_to_protected_file_still_refused(tmp_path):
    s = _settings(tmp_path)
    cmd = f"$d = '{tmp_path}\\data'; Get-Content $d\\desktop-token"
    refusal = guard.check_shell(s, cmd)
    assert refusal is not None and not refusal["ok"]


def test_reassigned_var_path_still_refused(tmp_path):
    s = _settings(tmp_path)
    cmd = (f"$d = '{tmp_path}\\tejis'; $d = Get-Content x.txt; "
           r"Remove-Item $d\engine -Recurse")
    refusal = guard.check_shell(s, cmd)
    assert refusal is not None and not refusal["ok"]


# -- red 2: findstr bina search string ----------------------------------------

def test_findstr_without_pattern_refused_before_run():
    out = shell_run.normalize_windows_command(
        r"cmd /c findstr /s /i engine", "auto", windows=True)
    # /s /i ke baad 'engine' pattern hai — ye chalega, refusal nahi.
    assert out["ok"]
    out = shell_run.normalize_windows_command(
        "findstr /s /i", "auto", windows=True)
    assert not out["ok"]
    assert "search" in out["error"].lower()
    assert "Select-String" in out["error"]


def test_findstr_in_pipe_without_pattern_refused():
    out = shell_run.normalize_windows_command(
        r"Get-Content C:\Users\tejis\legacy-convert\engine\recorder.py"
        r" | findstr", "auto", windows=True)
    assert not out["ok"]
    assert "Select-String" in out["error"]


def test_findstr_with_pattern_untouched():
    out = shell_run.normalize_windows_command(
        r'findstr /i "recorder" C:\Users\tejis\legacy-convert\engine\*.py',
        "auto", windows=True)
    assert out["ok"]


# -- red 3: '&' separator ------------------------------------------------------

def test_ampersand_chain_becomes_semicolon_not_refusal():
    out = shell_run.normalize_windows_command(
        r"Get-ChildItem C:\Users\tejis\legacy-convert & "
        r"Get-Content C:\Users\tejis\legacy-convert\engine\recorder.py"
        r" | Select-Object -First 5", "auto", windows=True)
    assert out["ok"], out
    assert out["shell"] == "powershell"
    assert " & " not in out["command"]
    assert ";" in out["command"]


def test_leading_call_operator_kept():
    out = shell_run.normalize_windows_command(
        r"& 'C:\Users\tejis\legacy-convert\run.exe' --help; "
        r"Get-ChildItem C:\Users\tejis\legacy-convert",
        "auto", windows=True)
    assert out["ok"], out
    assert out["command"].startswith("&")


# -- repeat loop guard ---------------------------------------------------------

def test_repeat_guard_blocks_third_identical_success():
    from ora_dot.repeat_guard import RepeatGuard
    g = RepeatGuard()
    args = {"path": r"C:\Users\tejis\legacy-convert\engine\recorder.py"}
    assert g.check("read_file", args) is None
    g.record("read_file", args, {"ok": True})
    assert g.check("read_file", args) is None
    g.record("read_file", args, {"ok": True})
    blocked = g.check("read_file", args)
    assert blocked is not None and not blocked["ok"]
    assert "already" in blocked["error"].lower()


def test_repeat_guard_resets_after_write():
    from ora_dot.repeat_guard import RepeatGuard
    g = RepeatGuard()
    args = {"command": r"Get-Content C:\x\recorder.py | Select-Object -First 50"}
    for _ in range(2):
        assert g.check("shell", args, read=True) is None
        g.record("shell", args, {"ok": True}, read=True)
    assert g.check("shell", args, read=True) is not None
    g.record("write_file", {"path": r"C:\x\recorder.py"}, {"ok": True})
    assert g.check("shell", args, read=True) is None


def test_repeat_guard_never_blocks_mutate_or_failed():
    from ora_dot.repeat_guard import RepeatGuard
    g = RepeatGuard()
    for _ in range(3):
        assert g.check("write_file", {"path": "x"}) is None
        g.record("write_file", {"path": "x"}, {"ok": True})
        assert g.check("read_file", {"path": "y"}) is None
        g.record("read_file", {"path": "y"}, {"ok": False, "error": "no"})
