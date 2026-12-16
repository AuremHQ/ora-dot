"""Encrypted daily backup + restore test (Phase 5).

Builds on the existing single-user backup (backend/ora_dot/backup.py,
passphrase Fernet zip) — this module adds the multi-user operational
layer that file does not have:

- Daily schedule helper: ``run_daily_if_due`` (call from the existing
  scheduler; no new daemon invented here).
- Encryption is MANDATORY here (passphrase required, PBKDF2-HMAC-
  SHA256 200k rounds + Fernet, same scheme as backup.py). An
  unencrypted daily backup of every user's data is a leak waiting.
- Retention 30 days: older backups pruned on each run.
- Manifest with per-file SHA-256; restore verifies BEFORE writing,
  refuses traversal members, restores to a staging dir first.
- DELETE SEMANTICS (written plainly, also in docs): deleting a user
  wipes live data immediately. Their data can still exist inside
  encrypted backups taken before the delete, for at most the 30-day
  retention, then those backups are pruned. A restore re-applies
  tombstones (kept OUTSIDE the backup, in the live store + a
  tombstones.json beside the backups) so a restored old backup can
  never resurrect a deleted user.
- ``restore_test``: decrypt + verify + open the restored DB read-only
  + row counts, without touching live data. Run it after every backup
  (run_daily_if_due does) so a corrupt backup is found the same day.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import sqlite3
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

from .hardening import PathTraversalError, safe_join, safe_member_name

MAGIC = b"DOTADMIN45BACKUP1\n"
RETENTION_DAYS = 30
_PBKDF2_ROUNDS = 200_000


class Backup45Error(RuntimeError):
    pass


def _key(passphrase: str, salt: bytes) -> bytes:
    import base64
    kdf = PBKDF2HMAC(algorithm=hashes.SHA256(), length=32, salt=salt,
                     iterations=_PBKDF2_ROUNDS)
    return base64.urlsafe_b64encode(kdf.derive(passphrase.encode()))


def _encrypt(data: bytes, passphrase: str) -> bytes:
    salt = os.urandom(16)
    return MAGIC + salt + Fernet(_key(passphrase, salt)).encrypt(data)


def _decrypt(data: bytes, passphrase: str) -> bytes:
    if not data.startswith(MAGIC):
        raise Backup45Error("not an admin45 backup (bad magic)")
    body = data[len(MAGIC):]
    salt, token = body[:16], body[16:]
    try:
        return Fernet(_key(passphrase, salt)).decrypt(token)
    except InvalidToken as e:
        raise Backup45Error("wrong passphrase or corrupt backup") from e


def build_backup(db_path: str | Path, extra_files: dict[str, Path],
                 passphrase: str, now: datetime | None = None,
                 db_member: str = "db/admin45.sqlite3") -> bytes:
    """Consistent DB snapshot (sqlite backup API) + named extra files,
    zipped with a sha256 manifest, then encrypted. ``extra_files``
    keys are member names (validated); values are local paths."""
    if not passphrase or len(passphrase) < 10:
        raise Backup45Error("backup passphrase required (10+ chars)")
    now = now or datetime.now(UTC)
    # Snapshot via backup API to a temp file. In-memory serialize
    # of a WAL-mode DB (real ora.sqlite3) cannot be deserialized
    # back ("unable to open database file" — header says WAL, no
    # -wal file beside it), so: backup to file, switch the copy to
    # rollback journal, then read its bytes.
    import tempfile
    src = sqlite3.connect(str(db_path))
    try:
        with tempfile.TemporaryDirectory() as td:
            snap_path = Path(td) / "snapshot.sqlite3"
            snap = sqlite3.connect(str(snap_path))
            try:
                src.backup(snap)
                snap.execute("PRAGMA journal_mode=DELETE")
            finally:
                snap.close()
            db_bytes = snap_path.read_bytes()
    finally:
        src.close()
    members: dict[str, bytes] = {safe_member_name(db_member): db_bytes}
    for name, path in extra_files.items():
        members[safe_member_name(name)] = Path(path).read_bytes()
    manifest = {
        "format": 1, "created_at": now.isoformat(),
        "files": {n: hashlib.sha256(b).hexdigest()
                  for n, b in members.items()},
    }
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in members.items():
            z.writestr(name, data)
        z.writestr("manifest.json", json.dumps(manifest, indent=2))
    return _encrypt(buf.getvalue(), passphrase)


def _open_verified(data: bytes, passphrase: str) -> dict[str, bytes]:
    raw = _decrypt(data, passphrase)
    try:
        z = zipfile.ZipFile(io.BytesIO(raw))
    except zipfile.BadZipFile as e:
        raise Backup45Error("backup payload is not a zip") from e
    names = z.namelist()
    for n in names:
        safe_member_name(n)  # raises PathTraversalError
    if "manifest.json" not in names:
        raise Backup45Error("manifest missing")
    manifest = json.loads(z.read("manifest.json"))
    out: dict[str, bytes] = {}
    for name, want in manifest.get("files", {}).items():
        safe_member_name(name)
        if name not in names:
            raise Backup45Error(f"manifest file missing in zip: {name}")
        blob = z.read(name)
        if hashlib.sha256(blob).hexdigest() != want:
            raise Backup45Error(f"sha256 mismatch: {name}")
        out[name] = blob
    extra = set(names) - set(out) - {"manifest.json"}
    if extra:
        raise Backup45Error(f"unlisted files in backup: {sorted(extra)}")
    return out


def restore_test(data: bytes, passphrase: str) -> dict:
    """Prove a backup restores, without touching live data."""
    members = _open_verified(data, passphrase)
    db_names = [n for n in members
                if n.startswith("db/") and n.endswith(".sqlite3")]
    if len(db_names) != 1:
        raise Backup45Error("db member missing or ambiguous")
    db_blob = members[db_names[0]]
    conn = sqlite3.connect(":memory:")
    try:
        try:
            conn.deserialize(db_blob)
            integrity = conn.execute(
                "PRAGMA integrity_check").fetchone()[0]
        except sqlite3.Error as e:
            raise Backup45Error(f"restored db khul nahi raha: {e}") from e
        tables = [r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
            " ORDER BY name")]
        counts = {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
                  for t in tables}
    finally:
        conn.close()
    if integrity != "ok":
        raise Backup45Error(f"integrity_check failed: {integrity}")
    return {"ok": True, "integrity": integrity, "tables": counts,
            "files": sorted(members)}


def restore_to(data: bytes, passphrase: str, dest_dir: str | Path,
               tombstones: list[dict] | None = None,
               tombstone_applier=None) -> dict:
    """Restore into dest_dir (staging). Caller swaps it live only
    after this succeeds. Tombstones are re-applied to the restored DB
    so deleted users stay deleted."""
    members = _open_verified(data, passphrase)
    dest = Path(dest_dir)
    dest.mkdir(parents=True, exist_ok=True)
    written = []
    for name, blob in members.items():
        target = safe_join(dest, name)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(blob)
        written.append(name)
    re_wiped = 0
    db_files = [dest / n for n in written
                if n.startswith("db/") and n.endswith(".sqlite3")]
    if tombstones and tombstone_applier is not None:
        # Wired app: AuthV2AdminStore over the restored ora.sqlite3
        # (mu_tombstones), not the reference Admin45Store.
        re_wiped = tombstone_applier(db_files[0], tombstones)
    elif tombstones:
        from .store import Admin45Store
        store = Admin45Store(dest / "db" / "admin45.sqlite3")
        try:
            re_wiped = store.apply_tombstones(tombstones)
        finally:
            store.close()
    return {"restored": written, "tombstones_reapplied": re_wiped,
            "db_path": str(db_files[0]) if db_files else None}


def prune_old(backup_dir: str | Path, retention_days: int = RETENTION_DAYS,
              now: datetime | None = None,
              prefix: str = "admin45") -> list[str]:
    now = now or datetime.now(UTC)
    cutoff = now - timedelta(days=retention_days)
    removed = []
    for f in Path(backup_dir).glob(f"{prefix}-*.dotbackup"):
        mtime = datetime.fromtimestamp(f.stat().st_mtime, UTC)
        if mtime < cutoff:
            f.unlink()
            removed.append(f.name)
    return removed


def run_daily_if_due(db_path: str | Path, backup_dir: str | Path,
                     passphrase: str, extra_files: dict[str, Path] | None = None,
                     tombstones: list[dict] | None = None,
                     now: datetime | None = None,
                     db_member: str = "db/admin45.sqlite3",
                     prefix: str = "admin45") -> dict:
    """Idempotent daily job: one backup per UTC day, restore-tested
    immediately, retention pruned, tombstones mirrored beside the
    backups (outside the encrypted file, so restore can re-apply)."""
    now = now or datetime.now(UTC)
    bdir = Path(backup_dir)
    bdir.mkdir(parents=True, exist_ok=True)
    name = f"{prefix}-{now.date().isoformat()}.dotbackup"
    target = bdir / name
    if target.exists():
        return {"ran": False, "reason": "today's backup exists",
                "file": name}
    data = build_backup(db_path, extra_files or {}, passphrase,
                        now=now, db_member=db_member)
    test = restore_test(data, passphrase)   # fail before writing junk
    tmp = target.with_suffix(".tmp")
    tmp.write_bytes(data)
    os.replace(tmp, target)
    if tombstones is not None:
        (bdir / "tombstones.json").write_text(
            json.dumps(tombstones, indent=2))
    pruned = prune_old(bdir, now=now, prefix=prefix)
    return {"ran": True, "file": name, "bytes": len(data),
            "restore_test": test, "pruned": pruned}
