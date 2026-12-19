"""2026-12-18 23:37 red: `(Get-ChildItem ... | ForEach-Object ...`
par run-time path refusal, halanke path listing se hi aa raha tha.

Agent ka aam shape: ForEach scriptblock me pehle pipeline item se
variable banta hai (`$p = $_.FullName`, `$name = $_.Name`), phir wahi
variable subpath ke saath use hota hai (`"$p\\x.py"`,
`"$base\\$name"`). Source listing pehle hi wall se guzar chuki hai,
isliye read step me ye refuse nahi hona chahiye. Mutate, `..`
traversal aur bahar se aaya (poisoned) variable ab bhi refuse.
"""
from types import SimpleNamespace

from ora_dot import guard


def _settings(tmp_path):
    home = tmp_path / "tejis"
    (home / "legacy-convert" / "engine").mkdir(parents=True)
    return SimpleNamespace(workdir=str(home),
                           data_dir=str(tmp_path / "data"),
                           db_path=str(tmp_path / "data" / "ora.sqlite3"))


def test_foreach_derived_var_subpath_read_allowed(tmp_path):
    s = _settings(tmp_path)
    base = str(tmp_path / "tejis" / "legacy-convert")
    cmd = (f"(Get-ChildItem '{base}' -Directory) | ForEach-Object "
           r"{ $p = $_.FullName; Get-ChildItem $p; "
           r"Get-Content $p\recorder.py }")
    assert guard.check_shell(s, cmd) is None


def test_foreach_name_var_under_literal_base_allowed(tmp_path):
    s = _settings(tmp_path)
    base = str(tmp_path / "tejis" / "legacy-convert")
    cmd = (f"$base = '{base}'; "
           "(Get-ChildItem $base -Directory) | ForEach-Object "
           r"{ $name = $_.Name; Get-ChildItem $base\$name }")
    assert guard.check_shell(s, cmd) is None


def test_foreach_join_path_derived_var_allowed(tmp_path):
    s = _settings(tmp_path)
    base = str(tmp_path / "tejis" / "legacy-convert")
    cmd = (f"(Get-ChildItem '{base}' -Directory) | ForEach-Object "
           r"{ $p = Join-Path $_.FullName 'engine'; "
           r"Get-ChildItem $p\sub }")
    assert guard.check_shell(s, cmd) is None


def test_foreach_derived_var_mutate_still_refused(tmp_path):
    s = _settings(tmp_path)
    base = str(tmp_path / "tejis" / "legacy-convert")
    cmd = (f"(Get-ChildItem '{base}' -Directory) | ForEach-Object "
           r"{ $p = $_.FullName; Remove-Item $p\engine -Recurse }")
    refusal = guard.check_shell(s, cmd)
    assert refusal is not None and not refusal["ok"]


def test_foreach_derived_var_traversal_still_refused(tmp_path):
    s = _settings(tmp_path)
    base = str(tmp_path / "tejis" / "legacy-convert")
    cmd = (f"(Get-ChildItem '{base}' -Directory) | ForEach-Object "
           r"{ $p = $_.FullName; Get-Content $p\..\..\data\desktop-token }")
    refusal = guard.check_shell(s, cmd)
    assert refusal is not None and not refusal["ok"]


def test_reassigned_derived_var_still_refused(tmp_path):
    s = _settings(tmp_path)
    base = str(tmp_path / "tejis" / "legacy-convert")
    cmd = (f"(Get-ChildItem '{base}' -Directory) | ForEach-Object "
           r"{ $p = $_.FullName; $p = Get-Content x.txt; "
           r"Get-Content $p\recorder.py }")
    refusal = guard.check_shell(s, cmd)
    assert refusal is not None and not refusal["ok"]


def test_pipeline_item_traversal_still_refused(tmp_path):
    s = _settings(tmp_path)
    base = str(tmp_path / "tejis" / "legacy-convert")
    cmd = (f"(Get-ChildItem '{base}') | ForEach-Object "
           r"{ Get-Content $_\..\..\data\desktop-token }")
    refusal = guard.check_shell(s, cmd)
    assert refusal is not None and not refusal["ok"]


def test_regression_415_mutate_commands_with_pipeline_item_refused(tmp_path):
    s = _settings(tmp_path)
    for cmd in (r"Remove-Item $($_.FullName)",
                r"Set-Content $($_.FullName) x",
                r"Move-Item $($_.FullName) y",
                r"Remove-Item $_.FullName",
                r"Remove-Item $($PSItem.FullName)"):
        refusal = guard.check_shell(s, cmd)
        assert refusal is not None and not refusal["ok"], cmd


def test_regression_415_foreach_read_with_pipeline_item_still_allowed(
        tmp_path):
    s = _settings(tmp_path)
    base = str(tmp_path / "tejis" / "legacy-convert")
    cmd = (f"(Get-ChildItem '{base}' -Directory) | ForEach-Object "
           r"{ Write-Host $($_.FullName) }")
    assert guard.check_shell(s, cmd) is None
