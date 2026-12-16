"""Forged-skill registry — one SQLite table, every fact about a skill.

Self-Ability Plan v3, Phase F1. Each row carries: name, version,
trigger, risk class (darja), test/scan/probe/lint status, dependencies,
use/fail counts, last used, forge cost, feedback, enabled flag and the
full validated manifest. Registration is the gate: a manifest that
fails validation (shape, whitelist P4, injection P13) or duplicates an
existing name is NOT registered — nothing half-stored.
"""

import json
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path

from .manifest import validate_manifest

STATUSES = ("pending", "pass", "fail")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS forged_skills (
    name TEXT PRIMARY KEY,
    version TEXT NOT NULL,
    trigger_json TEXT NOT NULL,
    risk_class TEXT NOT NULL,
    test_status TEXT NOT NULL DEFAULT 'pending',
    scan_status TEXT NOT NULL DEFAULT 'pending',
    probe_status TEXT NOT NULL DEFAULT 'pending',
    lint_status TEXT NOT NULL DEFAULT 'pending',
    dependencies_json TEXT NOT NULL DEFAULT '[]',
    use_count INTEGER NOT NULL DEFAULT 0,
    fail_count INTEGER NOT NULL DEFAULT 0,
    last_used_at TEXT,
    forge_cost REAL NOT NULL DEFAULT 0,
    feedback_json TEXT NOT NULL DEFAULT '[]',
    enabled INTEGER NOT NULL DEFAULT 1,
    manifest_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    archived_at TEXT
)
"""


class RegistryError(ValueError):
    """Registry refused the operation (duplicate, unknown skill, ...)."""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class SkillRegistry:
    """Thread-safe SQLite registry for forged skills."""

    def __init__(self, db_path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(str(self.db_path),
                                     check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute(_SCHEMA)
            # F3 migration: purani registry DB me archived_at nahi hai.
            cols = {r[1] for r in self._conn.execute(
                "PRAGMA table_info(forged_skills)")}
            if "archived_at" not in cols:
                self._conn.execute(
                    "ALTER TABLE forged_skills ADD COLUMN archived_at TEXT")
            self._conn.commit()

    # -- write ------------------------------------------------------

    def register(self, manifest_data, forge_cost: float = 0.0) -> dict:
        """Validate then store. Raises ManifestError for a bad/unsafe
        manifest and RegistryError for a duplicate name; on either,
        nothing is stored."""
        manifest = validate_manifest(manifest_data)
        now = _now()
        with self._lock:
            exists = self._conn.execute(
                "SELECT 1 FROM forged_skills WHERE name = ?",
                (manifest["name"],)).fetchone()
            if exists:
                raise RegistryError(
                    f"duplicate skill name {manifest['name']!r}: "
                    "already registered")
            self._conn.execute(
                """INSERT INTO forged_skills
                   (name, version, trigger_json, risk_class,
                    dependencies_json, forge_cost, manifest_json,
                    created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (manifest["name"], manifest["version"],
                 json.dumps(manifest["trigger"]), manifest["risk_class"],
                 json.dumps(manifest["dependencies"]), float(forge_cost),
                 json.dumps(manifest), now, now))
            self._conn.commit()
        return self.get(manifest["name"])

    def update_version(self, name: str, manifest_data) -> dict:
        """F5 repair path: same skill, naya version. Manifest dobara
        validate hota hai; use/fail history aur feedback bache rehte
        hain, skill wapas enabled ho jati hai. Purana version
        learning ledger me rehta hai (rollback/pinning wahi se)."""
        manifest = validate_manifest(manifest_data)
        if manifest["name"] != name:
            raise RegistryError(
                f"repair manifest name {manifest['name']!r} != {name!r}")
        with self._lock:
            cur = self._conn.execute(
                """UPDATE forged_skills SET version = ?, trigger_json = ?,
                   risk_class = ?, dependencies_json = ?,
                   test_status = 'pending', scan_status = 'pending',
                   probe_status = 'pending', lint_status = 'pending',
                   manifest_json = ?, enabled = 1, updated_at = ?
                   WHERE name = ?""",
                (manifest["version"], json.dumps(manifest["trigger"]),
                 manifest["risk_class"],
                 json.dumps(manifest["dependencies"]),
                 json.dumps(manifest), _now(), name))
            self._conn.commit()
            if cur.rowcount == 0:
                raise RegistryError(f"unknown skill {name!r}")
        return self.get(name)

    def set_enabled(self, name: str, enabled: bool) -> dict:
        with self._lock:
            cur = self._conn.execute(
                "UPDATE forged_skills SET enabled = ?, updated_at = ? "
                "WHERE name = ?", (1 if enabled else 0, _now(), name))
            self._conn.commit()
            if cur.rowcount == 0:
                raise RegistryError(f"unknown skill {name!r}")
        return self.get(name)

    def update_manifest(self, manifest_data) -> dict:
        """Naya version store karo (rollback history lifecycle me hai).
        Manifest phir se poora validate hota hai, gate statuses
        pending par wapas (F2 version pinning) — update ke raaste
        koi gate bypass nahi hota."""
        manifest = validate_manifest(manifest_data)
        with self._lock:
            cur = self._conn.execute(
                """UPDATE forged_skills SET version = ?,
                   trigger_json = ?, risk_class = ?,
                   test_status = 'pending', scan_status = 'pending',
                   probe_status = 'pending', lint_status = 'pending',
                   dependencies_json = ?, manifest_json = ?,
                   updated_at = ? WHERE name = ?""",
                (manifest["version"], json.dumps(manifest["trigger"]),
                 manifest["risk_class"],
                 json.dumps(manifest["dependencies"]),
                 json.dumps(manifest), _now(), manifest["name"]))
            self._conn.commit()
            if cur.rowcount == 0:
                raise RegistryError(
                    f"unknown skill {manifest['name']!r}")
        return self.get(manifest["name"])

    def set_archived(self, name: str, archived: bool) -> dict:
        """P8 archive: routing se bahar, registry se hati nahi."""
        with self._lock:
            cur = self._conn.execute(
                "UPDATE forged_skills SET archived_at = ?, "
                "updated_at = ? WHERE name = ?",
                (_now() if archived else None, _now(), name))
            self._conn.commit()
            if cur.rowcount == 0:
                raise RegistryError(f"unknown skill {name!r}")
        return self.get(name)

    def delete(self, name: str) -> None:
        with self._lock:
            cur = self._conn.execute(
                "DELETE FROM forged_skills WHERE name = ?", (name,))
            self._conn.commit()
            if cur.rowcount == 0:
                raise RegistryError(f"unknown skill {name!r}")

    def set_status(self, name: str, kind: str, status: str) -> dict:
        """kind: test/scan/probe/lint; status: pending/pass/fail."""
        if kind not in ("test", "scan", "probe", "lint"):
            raise RegistryError(f"unknown status kind {kind!r}")
        if status not in STATUSES:
            raise RegistryError(f"unknown status {status!r}")
        with self._lock:
            cur = self._conn.execute(
                f"UPDATE forged_skills SET {kind}_status = ?, "
                "updated_at = ? WHERE name = ?", (status, _now(), name))
            self._conn.commit()
            if cur.rowcount == 0:
                raise RegistryError(f"unknown skill {name!r}")
        return self.get(name)

    def record_use(self, name: str, ok: bool) -> dict:
        column = "use_count" if ok else "fail_count"
        with self._lock:
            cur = self._conn.execute(
                f"UPDATE forged_skills SET {column} = {column} + 1, "
                "last_used_at = ?, updated_at = ? WHERE name = ?",
                (_now(), _now(), name))
            self._conn.commit()
            if cur.rowcount == 0:
                raise RegistryError(f"unknown skill {name!r}")
        return self.get(name)

    def add_feedback(self, name: str, text: str) -> dict:
        entry = self.get(name)
        if entry is None:
            raise RegistryError(f"unknown skill {name!r}")
        feedback = entry["feedback"] + [str(text)]
        with self._lock:
            self._conn.execute(
                "UPDATE forged_skills SET feedback_json = ?, "
                "updated_at = ? WHERE name = ?",
                (json.dumps(feedback), _now(), name))
            self._conn.commit()
        return self.get(name)

    # -- read -------------------------------------------------------

    def _row_to_entry(self, row) -> dict:
        manifest = json.loads(row["manifest_json"])
        return {
            "name": row["name"],
            "version": row["version"],
            "description": manifest["description"],
            "trigger": json.loads(row["trigger_json"]),
            "risk_class": row["risk_class"],
            "permissions": manifest["permissions"],
            "input_schema": manifest["input_schema"],
            "output_schema": manifest["output_schema"],
            "test_status": row["test_status"],
            "scan_status": row["scan_status"],
            "probe_status": row["probe_status"],
            "lint_status": row["lint_status"],
            "dependencies": json.loads(row["dependencies_json"]),
            "use_count": row["use_count"],
            "fail_count": row["fail_count"],
            "last_used_at": row["last_used_at"],
            "forge_cost": row["forge_cost"],
            "feedback": json.loads(row["feedback_json"]),
            "enabled": bool(row["enabled"]),
            "archived": row["archived_at"] is not None,
            "archived_at": row["archived_at"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    def get(self, name: str):
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM forged_skills WHERE name = ?",
                (name,)).fetchone()
        return self._row_to_entry(row) if row else None

    def list(self, enabled_only: bool = False) -> list:
        query = "SELECT * FROM forged_skills"
        if enabled_only:
            # Routing ke liye: disabled AUR archived dono bahar (P8).
            query += " WHERE enabled = 1 AND archived_at IS NULL"
        query += " ORDER BY name"
        with self._lock:
            rows = self._conn.execute(query).fetchall()
        return [self._row_to_entry(r) for r in rows]
