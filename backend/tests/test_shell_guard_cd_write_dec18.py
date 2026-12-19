"""Screenshot 2026-12-18 20:31 chain: Get-ChildItem listing refused,
cd chain failure blamed on cd with no reason, write verify CRLF."""
import os
from pathlib import Path
from types import SimpleNamespace

from ora_dot import guard, trace


def _settings(tmp_path):
    home = tmp_path / "tejis"
    home.mkdir()
    return SimpleNamespace(workdir=str(home),
                           data_dir=str(tmp_path / "data"),
                           db_path=str(tmp_path / "data" / "ora.sqlite3"))


def test_get_childitem_pipeline_listing_not_refused(tmp_path):
    s = _settings(tmp_path)
    cmd = (r"Get-ChildItem C:\Users\tejis\legacy-convert -Recurse -File"
           r" | ForEach-Object { Write-Host $($_.FullName) }")
    assert guard.check_shell(s, cmd) is None


def test_get_childitem_home_var_listing_not_refused(tmp_path, monkeypatch):
    s = _settings(tmp_path)
    monkeypatch.delenv("HOME", raising=False)
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "tejis"))
    assert guard.check_shell(
        s, r"Get-ChildItem $HOME\legacy-convert") is None


def test_dynamic_path_mutate_still_refused(tmp_path):
    s = _settings(tmp_path)
    cmd = r"Remove-Item $($_.FullName)"
    refusal = guard.check_shell(s, cmd)
    assert refusal is not None and not refusal["ok"]


def test_cd_chain_label_names_every_step():
    label = trace.label_for("shell", {
        "command": r"cd C:\Users\tejis\legacy-convert; "
                   r"python engine\recorder.py; python engine\comparator.py"})
    assert "cd" in label and "python" in label
    assert label != "Running `cd`"


def test_write_verify_accepts_crlf_but_not_wrong_content():
    from ora_dot.tools import _write_verify_ok
    content = "line1\nline2\n"
    assert _write_verify_ok(content.encode(), content)
    assert _write_verify_ok(content.replace("\n", "\r\n").encode(), content)
    assert not _write_verify_ok(b"line1\r\nWRONG\r\n", content)
    assert not _write_verify_ok(b"line1\n", content)
