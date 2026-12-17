"""G6: connectors list must show Gmail/IG/FB honestly, and one
broken connector must not kill the whole list."""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import connectors
from ora_dot.config import Settings
from ora_dot.database import Database


def _setup(tmp_path):
    s = Settings(data_dir=tmp_path / "data", workdir=tmp_path)
    return s, Database(tmp_path / "data" / "ora.sqlite3")


def test_list_shows_gmail_instagram_facebook(tmp_path):
    s, db = _setup(tmp_path)
    names = {c["name"]: c for c in connectors.list_connectors(s, db)}
    assert "gmail" in names
    assert "instagram" in names
    assert names["instagram"]["status"] == "not_connected"
    assert "facebook" in names
    assert names["facebook"]["status"] == "planned"


def test_instagram_connected_from_registry(tmp_path):
    s, db = _setup(tmp_path)
    s.data_dir.mkdir(parents=True, exist_ok=True)
    (s.data_dir / "social-accounts.json").write_text(json.dumps(
        {"accounts": [{"platform": "instagram",
                       "account_id": "@auremloop"}]}))
    names = {c["name"]: c for c in connectors.list_connectors(s, db)}
    assert names["instagram"]["connected"] is True
    assert names["instagram"]["account"] == "@auremloop"


def test_one_broken_connector_does_not_kill_list(tmp_path, monkeypatch):
    s, db = _setup(tmp_path)

    def boom(settings, db):
        raise RuntimeError("db locked")

    monkeypatch.setattr(connectors.gmail, "status", boom)
    names = {c["name"]: c for c in connectors.list_connectors(s, db)}
    assert names["gmail"]["status"] == "error"
    assert "db locked" in names["gmail"]["setup_steps"][0]
    assert "instagram" in names and "facebook" in names
