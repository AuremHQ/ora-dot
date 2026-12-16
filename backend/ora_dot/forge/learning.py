"""Seekhna — forged skills se seekhna (Self-Ability v3, Phase F5).

- Fail-rate auto-disable: sample bada ho (``MIN_SAMPLE``) aur fail
  rate had se upar ho to skill khud disable + ledger me report.
  Ek-do fail par skill nahi marti; lagatar kharab skill chalti
  bhi nahi rehti.
- Repair path: sudhaar = naya version (purane se bada), registry
  update, purana version ledger me rollback ke liye. Running task
  apne version par pinned rehta hai (P6) — repair beech-task
  behavior nahi badalta.
- Ledger + monthly health: har outcome/feedback/repair/disable
  ledger me; mahine ki health report wahi se banti hai.
- User-feedback (P19): nayi skill par "naya" badge; user "galat"
  flag kare to ginati badhti hai — had par skill auto-disable
  *candidate* banti hai (khud disable nahi hoti, faisla report
  dekh kar hota hai). Sahi feedback candidate saaf kar deta hai.
- Capability summary card (D9): "tu kya kar sakta hai" — enabled
  forged skills ki saaf list, darja + naya badge ke saath.
"""

import json
import sqlite3
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .darja2 import darja_of

MIN_SAMPLE = 5            # itne outcomes ke baad hi fail-rate faisla
FAIL_RATE_LIMIT = 0.5     # is se upar fail = auto-disable
WRONG_FLAG_LIMIT = 3      # itne galat flag = auto-disable candidate
NEW_BADGE_DAYS = 7        # P19 naya badge window
NEW_BADGE_USES = 3        # ...ya itne se kam use

_SCHEMA = """
CREATE TABLE IF NOT EXISTS forge_ledger (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    skill TEXT NOT NULL,
    kind TEXT NOT NULL,
    detail_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS forge_versions (
    skill TEXT NOT NULL,
    version TEXT NOT NULL,
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    PRIMARY KEY (skill, version)
);
CREATE TABLE IF NOT EXISTS forge_feedback (
    skill TEXT PRIMARY KEY,
    wrong_flags INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL
);
"""


class LearningError(ValueError):
    """Repair/feedback refused (purana version, unknown skill, ...)."""


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _version_tuple(version: str) -> tuple:
    return tuple(int(p) for p in str(version).split("."))


def is_new(entry: dict, now: datetime | None = None) -> bool:
    """P19 naya badge: haal me bani ya abhi kam use hui skill."""
    now = now or _now()
    created = entry.get("created_at")
    try:
        created_dt = datetime.fromisoformat(created) if created else None
    except ValueError:
        created_dt = None
    if created_dt is not None:
        if created_dt.tzinfo is None:
            created_dt = created_dt.replace(tzinfo=timezone.utc)
        if now - created_dt <= timedelta(days=NEW_BADGE_DAYS):
            return True
        return entry.get("use_count", 0) < NEW_BADGE_USES and \
            now - created_dt <= timedelta(days=30)
    return entry.get("use_count", 0) < NEW_BADGE_USES


class LearningStore:
    """Ledger/versions/feedback over the same forge.sqlite3 file.
    Registry (F1) skill ki asal row rakhta hai; ye uske upar
    seekhne wali parat hai — koi doosri sachai nahi banti."""

    def __init__(self, registry, db_path):
        self.registry = registry
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(str(self.db_path),
                                     check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.executescript(_SCHEMA)
            self._conn.commit()

    # -- ledger ------------------------------------------------------

    def _log(self, skill: str, kind: str, detail: dict) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO forge_ledger (skill, kind, detail_json,"
                " created_at) VALUES (?, ?, ?, ?)",
                (skill, kind, json.dumps(detail), _now().isoformat()))
            self._conn.commit()

    def ledger(self, skill: str | None = None) -> list:
        query = "SELECT * FROM forge_ledger"
        args = ()
        if skill:
            query += " WHERE skill = ?"
            args = (skill,)
        query += " ORDER BY id"
        with self._lock:
            rows = self._conn.execute(query, args).fetchall()
        return [{"skill": r["skill"], "kind": r["kind"],
                 "detail": json.loads(r["detail_json"]),
                 "created_at": r["created_at"]} for r in rows]

    # -- outcomes / fail-rate auto-disable ----------------------------

    def record_outcome(self, name: str, ok: bool) -> dict:
        entry = self.registry.record_use(name, ok=ok)
        total = entry["use_count"] + entry["fail_count"]
        fail_rate = entry["fail_count"] / total if total else 0.0
        auto_disabled = False
        if entry["enabled"] and total >= MIN_SAMPLE \
                and fail_rate > FAIL_RATE_LIMIT:
            self.registry.set_enabled(name, False)
            auto_disabled = True
            self._log(name, "auto_disabled",
                      {"fail_rate": fail_rate, "total": total})
        self._log(name, "outcome",
                  {"ok": bool(ok), "fail_rate": fail_rate,
                   "auto_disabled": auto_disabled})
        return {"skill": name, "ok": bool(ok), "total": total,
                "fail_rate": fail_rate, "auto_disabled": auto_disabled}

    # -- repair + pinning (P6) ----------------------------------------

    def _remember_version(self, name: str, version: str,
                          note: str = "") -> None:
        with self._lock:
            self._conn.execute(
                "INSERT OR IGNORE INTO forge_versions"
                " (skill, version, note, created_at) VALUES (?, ?, ?, ?)",
                (name, version, note, _now().isoformat()))
            self._conn.commit()

    def versions(self, name: str) -> list:
        entry = self.registry.get(name)
        if entry is not None:
            self._remember_version(name, entry["version"])
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM forge_versions WHERE skill = ?",
                (name,)).fetchall()
        out = [{"version": r["version"], "note": r["note"],
                "created_at": r["created_at"]} for r in rows]
        out.sort(key=lambda v: _version_tuple(v["version"]))
        return out

    def pin(self, name: str) -> str:
        """Chal raha task is version par pinned (P6)."""
        entry = self.registry.get(name)
        if entry is None:
            raise LearningError(f"unknown skill {name!r}")
        self._remember_version(name, entry["version"])
        return entry["version"]

    def pinned_version(self, name: str, pinned: str) -> str:
        """Repair ke baad bhi pinned task purane version par hi
        rehta hai; version ledger me hona chahiye."""
        known = {v["version"] for v in self.versions(name)}
        if pinned not in known:
            raise LearningError(
                f"pinned version {pinned!r} of {name!r} not in ledger")
        return pinned

    def repair(self, name: str, manifest_data, note: str = "") -> dict:
        entry = self.registry.get(name)
        if entry is None:
            raise LearningError(f"unknown skill {name!r}")
        new_version = str(manifest_data.get("version", ""))
        try:
            newer = _version_tuple(new_version) > \
                _version_tuple(entry["version"])
        except ValueError:
            newer = False
        if not newer:
            raise LearningError(
                f"repair version {new_version!r} purane "
                f"{entry['version']!r} se bada hona chahiye")
        self._remember_version(name, entry["version"], "pre-repair")
        updated = self.registry.update_version(name, manifest_data)
        self._remember_version(name, updated["version"], note)
        self._log(name, "repair",
                  {"from": entry["version"], "to": updated["version"],
                   "note": note})
        return updated

    # -- P19 user feedback ---------------------------------------------

    def _wrong_flags(self, name: str) -> int:
        with self._lock:
            row = self._conn.execute(
                "SELECT wrong_flags FROM forge_feedback WHERE skill = ?",
                (name,)).fetchone()
        return row["wrong_flags"] if row else 0

    def _set_wrong_flags(self, name: str, count: int) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO forge_feedback (skill, wrong_flags,"
                " updated_at) VALUES (?, ?, ?)"
                " ON CONFLICT(skill) DO UPDATE SET"
                " wrong_flags = excluded.wrong_flags,"
                " updated_at = excluded.updated_at",
                (name, count, _now().isoformat()))
            self._conn.commit()

    def flag_wrong(self, name: str, text: str = "") -> dict:
        return self.feedback(name, ok=False, text=text)

    def feedback(self, name: str, ok: bool, text: str = "") -> dict:
        if self.registry.get(name) is None:
            raise LearningError(f"unknown skill {name!r}")
        if text:
            self.registry.add_feedback(name, text)
        flags = 0 if ok else self._wrong_flags(name) + 1
        self._set_wrong_flags(name, flags)
        candidate = flags >= WRONG_FLAG_LIMIT
        self._log(name, "feedback",
                  {"ok": bool(ok), "text": text, "wrong_flags": flags,
                   "auto_disable_candidate": candidate})
        return {"skill": name, "wrong_flags": flags,
                "auto_disable_candidate": candidate}

    # -- monthly health --------------------------------------------------

    def monthly_health(self, year: int, month: int) -> dict:
        prefix = f"{year:04d}-{month:02d}"
        entries = {e["name"]: e for e in self.registry.list()}
        per_skill = {name: {"name": name, "uses": 0, "fails": 0,
                            "fail_rate": 0.0, "wrong_flags":
                            self._wrong_flags(name),
                            "enabled": e["enabled"],
                            "version": e["version"],
                            "forge_cost": e["forge_cost"]}
                     for name, e in entries.items()}
        auto_disabled = []
        for event in self.ledger():
            if not event["created_at"].startswith(prefix):
                continue
            slot = per_skill.setdefault(
                event["skill"],
                {"name": event["skill"], "uses": 0, "fails": 0,
                 "fail_rate": 0.0, "wrong_flags": 0, "enabled": False,
                 "version": None, "forge_cost": 0})
            if event["kind"] == "outcome":
                slot["uses" if event["detail"].get("ok")
                     else "fails"] += 1
            elif event["kind"] == "auto_disabled":
                auto_disabled.append(event["skill"])
        for slot in per_skill.values():
            total = slot["uses"] + slot["fails"]
            slot["fail_rate"] = slot["fails"] / total if total else 0.0
        return {
            "month": prefix,
            "skills": sorted(per_skill.values(), key=lambda s: s["name"]),
            "auto_disabled": sorted(set(auto_disabled)),
            "total_forge_cost": sum(e["forge_cost"]
                                    for e in entries.values()),
        }

    # -- D9 capability summary -------------------------------------------

    def capability_summary(self) -> dict:
        """'Tu kya kar sakta hai' card: enabled forged skills saaf
        list me, darja + naya badge (P19) ke saath. Disabled skill
        capability nahi dikhti, sirf ginati aati hai."""
        skills, disabled = [], 0
        for entry in self.registry.list():
            if not entry["enabled"]:
                disabled += 1
                continue
            skills.append({
                "name": entry["name"],
                "version": entry["version"],
                "description": entry["description"],
                "darja": darja_of(entry["risk_class"]),
                "is_new": is_new(entry),
                "use_count": entry["use_count"],
                "fail_count": entry["fail_count"],
            })
        return {
            "kind": "capability_summary",
            "title": "Main kya kar sakta hun (forged skills)",
            "skills": skills,
            "disabled_count": disabled,
        }
