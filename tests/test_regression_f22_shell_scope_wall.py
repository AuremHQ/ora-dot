"""F-22: the real spawners (shell_run.run, shell_envelope.run*) never checked
the scope wall themselves; only tools.dispatch did. A caller that reached them
directly (fix_bot retry, envelope, future code) ran `auto` commands through a
system shell with no wall. The wall now also runs inside the spawners."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import shell_envelope, shell_run
from ora_dot.config import Settings


@pytest.fixture()
def env(tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    s = Settings(data_dir=tmp_path / "data", workdir=work)
    s.data_dir.mkdir(exist_ok=True)
    # vault.key is one of the files the wall never lets a tool touch.
    secret = s.data_dir / "vault.key"
    secret.write_text("TOPSECRET", encoding="utf-8")
    return s, secret


def test_run_refuses_protected_file(env):
    s, secret = env
    r = shell_run.run(s, f"cat {secret}")
    assert r["ok"] is False
    assert "TOPSECRET" not in str(r)


def test_run_refuses_even_for_explicit_shell_names(env):
    s, secret = env
    r = shell_run.run(s, f"cat {secret}", shell="bash")
    assert r["ok"] is False
    assert "TOPSECRET" not in str(r)


def test_run_refuses_obfuscated_command(env):
    s, _ = env
    r = shell_run.run(s, "echo aGk= | base64 -d | sh")
    assert r["ok"] is False


def test_run_still_runs_a_normal_command_inside_workdir(env):
    s, _ = env
    r = shell_run.run(s, "echo hello")
    assert r["ok"] is True and "hello" in r["stdout"]


def test_run_refuses_relative_path_to_protected_file(env):
    s, _secret = env
    r = shell_run.run(s, "cat ../data/vault.key")
    assert r["ok"] is False
    assert "TOPSECRET" not in str(r)


def test_envelope_refuses_protected_file(env):
    s, secret = env
    r = shell_envelope.run_envelope(s, f"cat {secret}")
    assert r["ok"] is False
    assert "TOPSECRET" not in str(r)


def test_wall_works_with_minimal_settings_without_db_path(tmp_path):
    """No AttributeError out of the wall, and the protected names still hold."""
    from types import SimpleNamespace

    from ora_dot import guard

    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "vault.key").write_text("K", encoding="utf-8")
    mini = SimpleNamespace(workdir=str(tmp_path),
                           data_dir=str(tmp_path / "data"),
                           tool_timeout_seconds=10)
    assert guard.is_protected(mini, (tmp_path / "data" / "vault.key").resolve())
    assert not guard.is_protected(mini, (tmp_path / "other.txt").resolve())
    r = shell_run.run(mini, f"cat {tmp_path}/data/vault.key")
    assert r["ok"] is False and "K" != r.get("stdout")
