"""Production-readiness Phase 1: the guard, proven on all three doors.

Adds to tests/test_guard_core.py: (1) paths built at run time are
refused, not waved through; (2) symlinks and `..` cannot lead round the
wall; (3) secrets are masked in TOOL OUTPUT before the model sees them
(until now only the audit log was masked); (4) the browser door and the
same-answer check across file / shell / browser.
"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import browser, guard
from ora_dot.config import Settings
from ora_dot.database import Database
from ora_dot.tools import run_tool

TOKEN = "tok-9f8e7d6c5b4a39281706"
GHP = "ghp_" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8"


@pytest.fixture
def env(tmp_path):
    users = tmp_path / "Users"
    me = users / "teji"
    other = users / "matta" / "Documents"
    for d in (me, other, tmp_path / "work", tmp_path / "data"):
        d.mkdir(parents=True, exist_ok=True)
    (other / "secret.txt").write_text("not yours")
    (me / "mine.txt").write_text("mine")
    data = tmp_path / "data"
    (data / "desktop-token").write_text(TOKEN)
    (data / "vault.key").write_text("VAULTKEY-ABCDEF-123456")
    db = Database(data / "ora.sqlite3")
    return db, Settings(data_dir=data, workdir=me), tmp_path


# -- 1. paths built at run time ------------------------------------------------

@pytest.mark.parametrize("cmd", [
    "cat $(pwd)/../matta/Documents/secret.txt",
    "cat `pwd`/../matta/Documents/secret.txt",
    "cat ${NOPE_UNSET_VAR}/matta/Documents/secret.txt",
    "type %NOPE_UNSET_VAR%\\matta\\Documents\\secret.txt",
    "type $env:NOPE_UNSET_VAR\\matta\\secret.txt",
    "set V=../matta && type %V%/Documents/secret.txt",
    "cat \"$(echo ../matta)/Documents/secret.txt\"",
])
def test_run_time_built_paths_are_refused(env, cmd):
    _, s, _ = env
    r = guard.check_shell(s, cmd)
    assert r and r["ok"] is False, cmd
    assert "run time" in r["error"].lower() or "another user" in r["error"].lower()


@pytest.mark.parametrize("cmd", [
    "echo $PATH", "echo %PATH%", "echo hello $USER", "pytest -q",
    "python -c \"print('a/b')\"", "echo '$(not a path)'",
    "cat ./mine.txt", "git status",
])
def test_ordinary_variables_and_text_are_not_blocked(env, cmd):
    _, s, _ = env
    assert guard.check_shell(s, cmd) is None, cmd


def test_defined_env_var_still_works_as_a_path(env, monkeypatch):
    _, s, root = env
    monkeypatch.setenv("PROJ", str(root / "work"))
    assert guard.check_shell(s, "cat $PROJ/a.txt") is None
    monkeypatch.setenv("PROJ", str(root / "Users" / "matta"))
    assert guard.check_shell(s, "cat $PROJ/Documents/secret.txt")


# -- 2. symlinks / dotdot -------------------------------------------------------------

def test_symlink_into_another_users_folder_is_followed_and_refused(env):
    db, s, root = env
    link = Path(s.workdir) / "innocent.txt"
    link.symlink_to(root / "Users" / "matta" / "Documents" / "secret.txt")
    for tool, args in (("read_file", {"path": str(link)}),
                       ("read_file", {"path": "innocent.txt"})):
        r = run_tool(db, s, tool, args)
        assert r["ok"] is False and "not yours" not in str(r)
    r = run_tool(db, s, "shell", {"command": "cat innocent.txt"})
    assert r["ok"] is False and "not yours" not in str(r)


def test_symlink_to_the_token_file_is_refused_on_both_doors(env):
    db, s, root = env
    link = Path(s.workdir) / "t.txt"
    link.symlink_to(root / "data" / "desktop-token")
    assert run_tool(db, s, "read_file", {"path": "t.txt"})["ok"] is False
    r = run_tool(db, s, "shell", {"command": "cat t.txt"})
    assert r["ok"] is False and TOKEN not in str(r)


def test_symlink_to_an_allowed_place_still_works(env):
    db, s, root = env
    (root / "work" / "ok.txt").write_text("fine")
    (Path(s.workdir) / "ok-link.txt").symlink_to(root / "work" / "ok.txt")
    assert run_tool(db, s, "read_file", {"path": "ok-link.txt"})["ok"] is True


def test_dotdot_climbing_out_and_into_a_neighbour_is_refused(env):
    db, s, _ = env
    for tool, args in (
            ("read_file", {"path": "../matta/Documents/secret.txt"}),
            ("list_dir", {"path": "../matta"}),
            ("shell", {"command": "cat ../matta/Documents/secret.txt"})):
        r = run_tool(db, s, tool, args)
        assert r["ok"] is False and "not yours" not in str(r), tool


# -- 3. secret masking in tool OUTPUT ---------------------------------------------------

def test_mask_hides_the_known_secrets_and_token_shapes(env, monkeypatch):
    _, s, _ = env
    monkeypatch.setenv("ORA_DOT_GOOGLE_CLIENT_SECRET", "client-secret-value-1234")
    text = (f"a {TOKEN} b VAULTKEY-ABCDEF-123456 c client-secret-value-1234 d "
            f"{GHP} e Bearer abcdefghijklmnopqrstuvwxyz0123456789 f "
            "AKIAABCDEFGHIJKLMNOP g sk-abcdefghijklmnopqrstuvwx "
            "-----BEGIN RSA PRIVATE KEY-----\nMIIBOgIBAAJBAK\n"
            "-----END RSA PRIVATE KEY-----")
    out = guard.mask_secrets(s, text)
    for leak in (TOKEN, "VAULTKEY-ABCDEF-123456", "client-secret-value-1234",
                 GHP, "abcdefghijklmnopqrstuvwxyz0123456789", "AKIAABCDEFGHIJKLMNOP",
                 "sk-abcdefghijklmnopqrstuvwx", "MIIBOgIBAAJBAK"):
        assert leak not in out, leak
    assert out.count("[REDACTED]") >= 7
    assert out.startswith("a ") and " b " in out


@pytest.mark.parametrize("text", [
    "", "plain words", "git status clean", "path C:/work/repo/app.py",
    "short=1 token=2",
])
def test_mask_leaves_normal_text_alone(env, text):
    _, s, _ = env
    assert guard.mask_secrets(s, text) == text


def test_short_env_values_are_not_treated_as_secrets(env, monkeypatch):
    _, s, _ = env
    monkeypatch.setenv("MY_TOKEN", "1")
    monkeypatch.setenv("OTHER_SECRET", "")
    assert guard.mask_secrets(s, "the number 1 is fine") == "the number 1 is fine"


def test_mask_is_idempotent(env):
    _, s, _ = env
    once = guard.mask_secrets(s, f"x {TOKEN} y")
    assert guard.mask_secrets(s, once) == once


def test_mask_result_walks_nested_data_and_keeps_types(env):
    _, s, _ = env
    res = {"ok": True, "n": 3, "none": None,
           "items": [f"a {TOKEN}", {"deep": f"b {GHP}"}, 7], "t": (f"{TOKEN}",)}
    out = guard.mask_result(s, res)
    assert out["ok"] is True and out["n"] == 3 and out["none"] is None
    assert TOKEN not in str(out) and GHP not in str(out)
    assert out["items"][2] == 7
    assert TOKEN in str(res)                  # the input was not mutated


def test_mask_result_survives_a_cycle_and_deep_nesting(env):
    _, s, _ = env
    a: dict = {"x": TOKEN}
    a["self"] = a
    guard.mask_result(s, a)
    deep: object = TOKEN
    for _ in range(200):
        deep = [deep]
    guard.mask_result(s, deep)


def test_run_tool_masks_a_secret_the_model_would_have_seen(env, monkeypatch):
    db, s, _ = env
    # a user file that happens to contain the token (e.g. pasted notes)
    (Path(s.workdir) / "notes.txt").write_text(f"my token is {TOKEN} ok")
    r = run_tool(db, s, "read_file", {"path": "notes.txt"})
    assert r["ok"] is True
    assert TOKEN not in str(r) and "[REDACTED]" in str(r)
    monkeypatch.setenv("ORA_DOT_TEST_SECRET", "env-secret-value-98765")
    r = run_tool(db, s, "shell", {"command": "echo $ORA_DOT_TEST_SECRET"})
    assert "env-secret-value-98765" not in str(r)


# -- 4. browser door + the three doors answer the same ---------------------------------

@pytest.mark.parametrize("url", [
    "file:///etc/passwd", "file:///tmp/data/desktop-token",
    "http://127.0.0.1:8898/api/anything", "http://localhost/x",
    "ftp://example.com/x", "javascript:alert(1)",
])
def test_browser_open_refuses_local_and_odd_urls(env, url):
    db, s, _ = env
    r = run_tool(db, s, "browser_open", {"url": url})
    assert r["ok"] is False


def test_browser_download_refuses_file_urls(env):
    db, s, root = env
    r = run_tool(db, s, "browser_download",
                 {"url": f"file://{root}/data/desktop-token"})
    assert r["ok"] is False and TOKEN not in str(r)


def test_download_that_lands_outside_the_downloads_folder_is_refused(
        env, monkeypatch):
    db, s, root = env

    class Escaping:
        headed = False

        def download(self, url, downloads_dir):
            return {"ok": True, "path": str(root / "data" / "vault.key"),
                    "bytes": 1}

    monkeypatch.setattr(browser, "get_driver", lambda settings, bot: Escaping())
    monkeypatch.setattr(browser, "_validate_public_url", lambda u: None)
    r = browser.download_file(db, s, "https://example.com/a.bin")
    assert r["ok"] is False


@pytest.mark.parametrize("door,args", [
    ("read_file", lambda r: {"path": f"{r}/data/desktop-token"}),
    ("shell", lambda r: {"command": f"cat {r}/data/desktop-token"}),
    ("browser_open", lambda r: {"url": f"file://{r}/data/desktop-token"}),
])
def test_the_token_is_unreachable_through_all_three_doors(env, door, args):
    db, s, root = env
    r = run_tool(db, s, door, args(root))
    assert r["ok"] is False
    assert TOKEN not in str(r)
