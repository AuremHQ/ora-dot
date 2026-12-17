"""Vault key CRLF regression (Teji, 2026-12-16).

PC par token save "Could not save. Try again." de raha tha. Server log:
ValueError: vault key file .../vault.key is corrupt.

Asli wajah: vault.key ka DPAPI magic header text-copy me
"DOT-DPAPI-v1\\n" se "DOT-DPAPI-v1\\r\\n" ho gaya tha. dpapi.is_wrapped
sirf LF wala magic pehchanta tha, isliye get_key ne wrapped blob ko
plaintext Fernet key samjha aur "corrupt" bolke 500 de diya. Blob khud
bilkul sahi tha — header theek karte hi unprotect + Fernet + purana
login decrypt sab pass hue.

Fix: CRLF magic bhi wrapped mana jaye, unprotect chale, aur file
canonical LF magic par self-heal ho jaye. Corrupt key par save 500
nahi, saaf error dict de.
"""

import sys
from pathlib import Path

import pytest
from cryptography.fernet import Fernet

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from ora_dot import dpapi, vault  # noqa: E402


@pytest.fixture()
def fake_dpapi(monkeypatch):
    """DPAPI ka nakli version: blob = ulta bytes. Asli crypt32 sirf
    Windows PC par hai; format logic yahin test hota hai."""
    monkeypatch.setattr(dpapi, "_call_protect", lambda data: data[::-1])
    monkeypatch.setattr(dpapi, "_call_unprotect", lambda blob: blob[::-1])
    monkeypatch.setattr(dpapi, "is_available", lambda: True)
    return dpapi


def _write_crlf_key(data_dir: Path) -> bytes:
    key = Fernet.generate_key()
    wrapped = dpapi.protect(key)
    crlf = wrapped.replace(b"DOT-DPAPI-v1\n", b"DOT-DPAPI-v1\r\n", 1)
    assert crlf != wrapped
    (data_dir / "vault.key").write_bytes(crlf)
    return key


def test_crlf_magic_is_wrapped(fake_dpapi):
    key = Fernet.generate_key()
    crlf = dpapi.protect(key).replace(
        b"DOT-DPAPI-v1\n", b"DOT-DPAPI-v1\r\n", 1)
    assert dpapi.is_wrapped(crlf)
    assert dpapi.unprotect(crlf) == key


def test_get_key_loads_crlf_wrapped_key(fake_dpapi, tmp_path):
    key = _write_crlf_key(tmp_path)
    assert vault.get_key(tmp_path) == key


def test_get_key_self_heals_crlf_header(fake_dpapi, tmp_path):
    key = _write_crlf_key(tmp_path)
    vault.get_key(tmp_path)
    raw = (tmp_path / "vault.key").read_bytes()
    assert raw.startswith(b"DOT-DPAPI-v1\n")
    assert b"\r\n" not in raw.split(b"\n", 1)[0]
    # healed file dobara load ho, wahi key mile
    assert vault.get_key(tmp_path) == key


def test_encrypt_decrypt_with_crlf_key(fake_dpapi, tmp_path):
    _write_crlf_key(tmp_path)
    token = vault.encrypt_secret(tmp_path, "dummy-token-value")
    assert vault.decrypt_secret(tmp_path, token) == "dummy-token-value"


def test_key_writes_are_binary_mode():
    # Asli jad: Windows par os.open bina O_BINARY ke TEXT mode hai —
    # har LF byte CRLF ban jata hai. Yahi vault.key header ko
    # "DOT-DPAPI-v1\r\n" bana raha tha, aur blob ke LF byte ko bhi
    # bigaad sakta tha. Teeno key-write jagah binary honi chahiye.
    src = (ROOT / "backend/ora_dot/vault.py").read_text()
    assert '_O_BINARY = getattr(os, "O_BINARY", 0)' in src
    assert src.count("| _O_BINARY") == 3


def test_corrupt_key_save_returns_error_not_500(tmp_path):
    # Sach me corrupt key: save crash (500) nahi, saaf error dict de,
    # taaki card "try again" ki jagah asli wajah dikha sake.
    (tmp_path / "vault.key").write_bytes(b"not-a-key-at-all")
    from ora_dot.database import Database
    db = Database(tmp_path / "t.sqlite3")
    result = vault.save_card_credential(
        db, tmp_path, "github", "token", "dummy-token-value")
    assert result["ok"] is False
    assert "vault" in result["error"].lower()
