"""Tool-level block on another user's folders (Dec 15 2026).

On a shared PC the model walked into C:\\Users\\<someone else>\\...
The prompt already says "never invent a path"; the prompt is not a
wall. The wall is here: file tools refuse a path inside ANOTHER
account's profile (a sibling of the user's own home under Users/ or
home/). The user's own home and everything outside the accounts
folder (a project on D:\\, the repo) stay fully reachable, which keeps
the "full reach" rule.
"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot.config import Settings
from ora_dot.database import Database
from ora_dot.tools import run_tool


@pytest.fixture
def env(tmp_path):
    users = tmp_path / "Users"
    me = users / "teji"
    other = users / "matta" / "Documents" / "ORCA"
    for d in (me, other, users / "Public", tmp_path / "work" / "repo"):
        d.mkdir(parents=True)
    (other / "secret.txt").write_text("not yours")
    (me / "mine.txt").write_text("mine")
    (users / "Public" / "shared.txt").write_text("shared")
    (tmp_path / "work" / "repo" / "app.py").write_text("print(1)")
    data = tmp_path / "data"
    data.mkdir()
    db = Database(data / "t.sqlite3")
    return db, Settings(data_dir=data, workdir=me), tmp_path


FOREIGN = "Users/matta/Documents/ORCA"


@pytest.mark.parametrize("tool,args", [
    ("read_file", {"path": "{r}/secret.txt"}),
    ("list_dir", {"path": "{r}"}),
    ("write_file", {"path": "{r}/new.txt", "content": "x"}),
    ("delete_file", {"path": "{r}/secret.txt"}),
])
def test_foreign_account_path_is_refused_for_every_file_tool(env, tool, args):
    db, s, root = env
    a = {k: v.format(r=str(root / FOREIGN)) if isinstance(v, str) else v
         for k, v in args.items()}
    r = run_tool(db, s, tool, a)
    assert r["ok"] is False
    assert "another user" in r["error"].lower()
    assert str(s.workdir) in r["error"]          # points back to the real home
    assert (root / FOREIGN / "secret.txt").read_text() == "not yours"
    assert not (root / FOREIGN / "new.txt").exists()


def test_dotdot_traversal_into_another_account_is_refused(env):
    db, s, _root = env
    r = run_tool(db, s, "read_file",
                 {"path": "../matta/Documents/ORCA/secret.txt"})
    assert r["ok"] is False and "another user" in r["error"].lower()


def test_symlink_into_another_account_is_refused(env):
    db, s, root = env
    link = s.workdir / "shortcut"
    try:
        link.symlink_to(root / FOREIGN, target_is_directory=True)
    except OSError:
        pytest.skip("symlinks not available")
    r = run_tool(db, s, "read_file", {"path": "shortcut/secret.txt"})
    assert r["ok"] is False and "another user" in r["error"].lower()


def test_own_home_and_outside_paths_still_work(env):
    db, s, root = env
    assert run_tool(db, s, "read_file", {"path": "mine.txt"})["ok"] is True
    assert run_tool(db, s, "list_dir",
                    {"path": str(root / "work" / "repo")})["ok"] is True
    assert run_tool(db, s, "read_file",
                    {"path": str(root / "work" / "repo" / "app.py")})["ok"] is True


def test_public_profile_is_still_readable(env):
    db, s, root = env
    r = run_tool(db, s, "read_file",
                 {"path": str(root / "Users" / "Public" / "shared.txt")})
    assert r["ok"] is True


def test_home_not_under_an_accounts_folder_blocks_nothing(tmp_path):
    """A home like /srv/dot has no Users/home parent: no sibling wall."""
    home = tmp_path / "srv" / "dot"
    sib = tmp_path / "srv" / "other"
    home.mkdir(parents=True)
    sib.mkdir(parents=True)
    (sib / "f.txt").write_text("ok")
    data = tmp_path / "d"
    data.mkdir()
    s = Settings(data_dir=data, workdir=home)
    r = run_tool(Database(data / "t.sqlite3"), s, "read_file",
                 {"path": str(sib / "f.txt")})
    assert r["ok"] is True


def test_refusal_never_leaks_the_file_content(env):
    db, s, root = env
    r = run_tool(db, s, "read_file",
                 {"path": str(root / FOREIGN / "secret.txt")})
    assert "not yours" not in str(r)
