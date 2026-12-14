"""Unit tests for the Obscura browser-engine option.

These tests cover engine selection, binary resolution, version and
checksum pinning, and the worker start payload. No real browser is
launched here; live end-to-end coverage lives in
tests/test_browser_obscura_live.py (gated on ORA_DOT_BROWSER_SMOKE=1).

Pinned release: Obscura v0.2.8 (h4ckf0r0day/obscura, Apache-2.0).
Archive sha256 (release assets):
  Linux x86_64 tar.gz:
    f651a7f478affbc386d2b1a64b8583893b7d81760fb00de7b1ce75a7f8c244ec
  Windows x86_64 zip:
    467bce9ce8b3c8dbc5759b0da3aa22737b6d2ceba50c819bb602093768a54417
Extracted binary sha256 (checked by the driver at start):
  Linux x86_64 `obscura`:
    5d12335cce2dcee0d70c890210108f71d1ff283fd6698f772d3a796bc448807c
  Windows x86_64 `obscura.exe`:
    f9ce0cc50444b22e68beed1c2b9721efbcfe77a872e31dfd26eddea545695b8f
"""

from __future__ import annotations

import hashlib
import stat
from pathlib import Path

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
from ora_dot.browser import BrowserWorker
from ora_dot.browser_worker import (
    OBSCURA_BINARY_SHA256,
    OBSCURA_VERSION,
    ObscuraError,
    _check_obscura_version,
    _resolve_obscura_binary,
    _verify_obscura_binary_hash,
)
from ora_dot.config import Settings


def _stub_obscura(path: Path, version_line: str) -> Path:
    path.write_text(
        "#!/usr/bin/env python3\n"
        "import sys\n"
        f"print({version_line!r})\n"
    )
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


def test_settings_browser_engine_defaults(tmp_path):
    settings = Settings(data_dir=tmp_path, workdir=tmp_path)
    assert settings.browser_engine == "chromium"
    assert settings.obscura_path == ""


def test_settings_browser_engine_from_env(tmp_path, monkeypatch):
    monkeypatch.setenv("ORA_DOT_BROWSER_ENGINE", "obscura")
    monkeypatch.setenv("ORA_DOT_OBSCURA_PATH", "/opt/obscura/bin/obscura")
    settings = Settings.from_env()
    assert settings.browser_engine == "obscura"
    assert settings.obscura_path == "/opt/obscura/bin/obscura"


def test_resolve_obscura_binary_explicit_missing(tmp_path):
    with pytest.raises(ObscuraError, match="not found"):
        _resolve_obscura_binary(str(tmp_path / "no-such-obscura"))


def test_resolve_obscura_binary_on_path(tmp_path, monkeypatch):
    stub = _stub_obscura(tmp_path / "obscura", "obscura 0.2.8")
    monkeypatch.setenv("PATH", str(tmp_path))
    assert _resolve_obscura_binary("") == str(stub)


def test_resolve_obscura_binary_explicit_not_executable(tmp_path):
    plain = tmp_path / "obscura"
    plain.write_text("not an executable")
    with pytest.raises(ObscuraError):
        _resolve_obscura_binary(str(plain))


def test_check_obscura_version_ok(tmp_path):
    stub = _stub_obscura(tmp_path / "obscura", "obscura 0.2.8")
    assert _check_obscura_version(str(stub)) == OBSCURA_VERSION


def test_check_obscura_version_mismatch(tmp_path):
    stub = _stub_obscura(tmp_path / "obscura", "obscura 0.2.7")
    with pytest.raises(ObscuraError, match="version"):
        _check_obscura_version(str(stub))


def test_check_obscura_version_missing_binary(tmp_path):
    with pytest.raises(ObscuraError):
        _check_obscura_version(str(tmp_path / "no-such-obscura"))


def test_verify_obscura_binary_hash_ok(tmp_path):
    binary = tmp_path / "obscura"
    binary.write_bytes(b"fake-obscura-bytes")
    digest = hashlib.sha256(b"fake-obscura-bytes").hexdigest()
    _verify_obscura_binary_hash(str(binary), digest)


def test_verify_obscura_binary_hash_mismatch(tmp_path):
    binary = tmp_path / "obscura"
    binary.write_bytes(b"fake-obscura-bytes")
    with pytest.raises(ObscuraError, match="checksum"):
        _verify_obscura_binary_hash(str(binary), "0" * 64)


def test_pinned_obscura_hashes_known():
    # The pinned extracted-binary hashes are recorded for the two
    # platforms the driver verifies at start. Add a platform here
    # only when its extracted binary has been hashed from the
    # verified release archive.
    assert OBSCURA_BINARY_SHA256["linux-x86_64"] == (
        "5d12335cce2dcee0d70c890210108f71d1ff283fd6698f772d3a796bc448807c"
    )
    assert OBSCURA_BINARY_SHA256["windows-x86_64"] == (
        "f9ce0cc50444b22e68beed1c2b9721efbcfe77a872e31dfd26eddea545695b8f"
    )


def test_worker_start_sends_engine(tmp_path, monkeypatch):
    settings = Settings(data_dir=tmp_path, workdir=tmp_path)
    settings.browser_engine = "obscura"
    settings.obscura_path = "/opt/obscura/bin/obscura"
    worker = BrowserWorker(settings)
    sent: dict = {}

    def fake_send(command, timeout=10.0, **kwargs):
        sent.update(command)
        return {"ok": True, "started": True, "engine": "obscura"}

    monkeypatch.setattr(worker, "_send_locked", fake_send)
    worker.start()
    assert sent["engine"] == "obscura"
    assert sent["obscura_path"] == "/opt/obscura/bin/obscura"
    assert worker.engine == "obscura"


def test_worker_start_defaults_to_chromium_engine(tmp_path, monkeypatch):
    settings = Settings(data_dir=tmp_path, workdir=tmp_path)
    worker = BrowserWorker(settings)
    sent: dict = {}

    def fake_send(command, timeout=10.0, **kwargs):
        sent.update(command)
        return {"ok": True, "started": True, "engine": "chromium"}

    monkeypatch.setattr(worker, "_send_locked", fake_send)
    worker.start()
    assert sent["engine"] == "chromium"
    assert sent["obscura_path"] == ""
    assert worker.engine == "chromium"


def test_worker_start_unknown_engine_normalises_to_chromium(tmp_path, monkeypatch):
    settings = Settings(data_dir=tmp_path, workdir=tmp_path)
    settings.browser_engine = "firefox"
    worker = BrowserWorker(settings)
    sent: dict = {}

    def fake_send(command, timeout=10.0, **kwargs):
        sent.update(command)
        return {"ok": True, "started": True, "engine": "chromium"}

    monkeypatch.setattr(worker, "_send_locked", fake_send)
    worker.start()
    assert sent["engine"] == "chromium"
    assert worker.engine == "chromium"


def test_worker_engine_attribute_defaults_to_chromium(tmp_path):
    settings = Settings(data_dir=tmp_path, workdir=tmp_path)
    assert BrowserWorker(settings).engine == "chromium"
