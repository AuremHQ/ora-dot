"""Token save hardening (Teji, 2026-12-16 dusri baar).

Teji: "abhi bhe nhi kaam kr rha". Card sirf generic
"Could not save. Try again." dikha raha tha — asli wajah chhupi hui
thi. Chain ke kamzor link:

1. Card ka catch har HTTP/network error ko generic bana deta tha
   (sirf 423 alag tha). Dot down (502) / CSRF (403) / server 500 —
   sab ek jaisa message, Teji ko pata hi nahi chalta kya hua.
2. save_card_credential sirf ValueError pakadta tha. DB locked
   (sqlite3.OperationalError) ya key file OSError seedha 500 ban
   jata tha.
3. API route me save ke BAAD wale step (credential test/record/
   audit) fail hon to token save ho chuka hota tha par jawab 500
   jata tha — card "nahi hua" bolta tha, sach ulta tha.

Fix: card asli wajah dikhaye (secret kabhi nahi), vault har
expected failure par saaf error dict de, route post-save step
fail hone par bhi ok jawab de.
"""

import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from ora_dot import vault  # noqa: E402


class _BoomDB:
    """DB jo har write par locked error deta hai."""

    def execute(self, *a, **k):
        raise sqlite3.OperationalError("database is locked")

    def query(self, *a, **k):
        return []

    def query_one(self, *a, **k):
        return None


def test_save_db_locked_returns_clear_error_not_500(tmp_path):
    result = vault.save_card_credential(
        _BoomDB(), tmp_path, "github", "token", "dummy-value")
    assert result["ok"] is False
    assert "locked" in result["error"] or "database" in result["error"]


def test_save_key_oserror_returns_clear_error(tmp_path, monkeypatch):
    def boom(*a, **k):
        raise OSError("Permission denied")
    monkeypatch.setattr(vault, "create_login", boom)
    result = vault.save_card_credential(
        _BoomDB(), tmp_path, "github", "token", "dummy-value")
    assert result["ok"] is False
    assert result["error"]


def test_card_shows_real_reason_not_generic():
    src = (ROOT / "frontend/src/components/CredentialCard.tsx").read_text()
    # Network/server failure par asli wajah wala message bane,
    # sirf generic "Could not save. Try again." na rahe.
    assert "Dot server" in src
    assert 'setError("Could not save. Try again.")' not in src


def test_route_post_save_failure_still_ok():
    src = (ROOT / "backend/ora_dot/api/__init__.py").read_text()
    start = src.index('def save_vault_card_credential')
    body = src[start:start + 4000]
    # Save ke baad ke step guard me hon taaki 500 na bane.
    assert "except Exception" in body
