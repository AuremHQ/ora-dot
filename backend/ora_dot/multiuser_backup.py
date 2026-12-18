"""G5 — encrypted backup schedule + passphrase flow (wired app).

Passphrase ka rule, saaf:
- Passphrase kabhi argv, env, database, log ya API se nahi aata.
- Owner ek baar PC par local CLI se set karta hai (getpass, do baar):
      python -m ora_dot.multiuser_backup --data-dir <data_dir> set-passphrase
  File ``<data_dir>/backup-passphrase`` mode 0600 me rehti hai —
  wahi trust model jo desktop-token ka hai (PC ka user = owner).
  Backup file ke saath passphrase kabhi nahi rakha jata; backup
  dusri jagah copy karo, passphrase sirf PC par + owner ke paas
  (password manager me likh lo — bhool gaye to backup nahi khulega,
  koi recovery nahi hai, ye sach pehle din se).
- Rotate: ``set-passphrase --rotate`` purani passphrase badalta hai;
  purane backups purani passphrase se hi khulenge (warning print
  hota hai, confirm lazmi).

Schedule: multiuser.install() ek daemon thread chalata hai jo har
ghante ``run_daily_if_due`` dekhta hai — ek din me ek encrypted
backup (``ora-dot-YYYY-MM-DD.dotbackup``), restore-test turant,
30 din retention, tombstones backup ke bahar mirror. Passphrase set
nahi hai to thread kuch nahi karta aur status saaf bolta hai
"not configured" — plain backup chup-chaap kabhi nahi banta.

Backup me kya jata hai: ora.sqlite3 ka consistent snapshot +
``data/users/<id>/`` ke files (member ke apne folder). Desktop
token, vault key, passphrase file, browser profile — kabhi nahi.

Restore hamesha staging folder me hota hai, live DB par kabhi
overwrite nahi; tombstones dobara lagte hain taaki deleted user
wapas na aaye. Live swap owner haath se, Dot band karke karta hai.
"""

from __future__ import annotations

import argparse
import getpass
import os
import subprocess
import sys
import threading
from datetime import UTC, datetime
from pathlib import Path

from .admin45 import backup45
from .admin45.backup45 import Backup45Error

PASSPHRASE_FILE = "backup-passphrase"
PASSPHRASE_MIN = 12
BACKUP_PREFIX = "ora-dot"
DB_MEMBER = "db/ora.sqlite3"
# Kabhi backup me nahi: secrets + machine-local state.
_NEVER_INCLUDE = {PASSPHRASE_FILE, "desktop-token", "vault.key",
                  "local.env"}


class BackupConfigError(RuntimeError):
    pass


def passphrase_path(data_dir) -> Path:
    return Path(data_dir) / PASSPHRASE_FILE


def read_passphrase(data_dir) -> str | None:
    try:
        text = passphrase_path(data_dir).read_text(
            encoding="utf-8").strip()
    except OSError:
        return None
    return text or None


def set_passphrase(data_dir, passphrase: str, rotate: bool = False) -> Path:
    if not passphrase or len(passphrase) < PASSPHRASE_MIN:
        raise BackupConfigError(
            f"passphrase must be at least {PASSPHRASE_MIN} characters")
    path = passphrase_path(data_dir)
    if path.exists() and not rotate:
        raise BackupConfigError(
            "a passphrase is already set — use --rotate to change it "
            "(old backups will still open only with the old passphrase)")
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(PASSPHRASE_FILE + ".tmp")
    fd = os.open(tmp, os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600)
    try:
        os.write(fd, (passphrase + "\n").encode("utf-8"))
    finally:
        os.close(fd)
    os.replace(tmp, path)
    _restrict_passphrase_file(path)
    return path


def _restrict_passphrase_file(path: Path) -> None:
    """Passphrase file sirf owner padh sake.

    POSIX par chmod 0600. Windows par chmod no-op hai (file 666
    reh jati thi — deployed build test me pakda, 2026-12-16),
    isliye icacls se inheritance band + sirf current user ko
    full control. ACL na lage to passphrase file rakhi nahi
    jati — insecure file chup-chaap kabhi nahi.
    """
    if os.name != "nt":
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
        return
    user = os.environ.get("USERNAME", "")
    if not user:
        path.unlink(missing_ok=True)
        raise BackupConfigError(
            "Windows username not found — the passphrase file ACL "
            "cannot be restricted, so the file was not kept")
    r = subprocess.run(
        ["icacls", str(path), "/inheritance:r",
         "/grant:r", f"{user}:F"],
        capture_output=True, text=True, timeout=30)
    if r.returncode != 0:
        path.unlink(missing_ok=True)
        raise BackupConfigError(
            "passphrase file ACL restriction failed — file not kept: "
            + (r.stderr or r.stdout).strip()[:200])


def user_files(data_dir) -> dict[str, Path]:
    """data/users/<id>/... files, member naam ke saath. Secrets nahi."""
    root = Path(data_dir) / "users"
    out: dict[str, Path] = {}
    if not root.is_dir():
        return out
    for path in sorted(root.rglob("*")):
        if path.is_file() and path.name not in _NEVER_INCLUDE:
            out["users/" + path.relative_to(root).as_posix()] = path
    return out


def backup_status(data_dir, backup_dir) -> dict:
    """Owner ko dikhne wala status — passphrase kabhi nahi."""
    bdir = Path(backup_dir)
    files = sorted(bdir.glob(f"{BACKUP_PREFIX}-*.dotbackup")) \
        if bdir.is_dir() else []
    latest = files[-1] if files else None
    return {
        "configured": read_passphrase(data_dir) is not None,
        "backup_dir": str(bdir),
        "backups": len(files),
        "latest": latest.name if latest else None,
        "latest_bytes": latest.stat().st_size if latest else None,
        "retention_days": backup45.RETENTION_DAYS,
        "delete_semantics": (
            "User delete = live data is gone at once; in old encrypted "
            "backups their data may remain for at most 30 days, "
            "then retention clears it. On restore, a deleted user "
            "does not come back (tombstone)."),
    }


def run_backup_now(db_path, data_dir, backup_dir, tombstones=None,
                   now=None) -> dict:
    passphrase = read_passphrase(data_dir)
    if passphrase is None:
        raise BackupConfigError(
            "backup passphrase is not set — run on the PC: "
            "python -m ora_dot.multiuser_backup --data-dir <data_dir> "
            "set-passphrase")
    return backup45.run_daily_if_due(
        db_path, backup_dir, passphrase,
        extra_files=user_files(data_dir), tombstones=tombstones,
        now=now, db_member=DB_MEMBER, prefix=BACKUP_PREFIX)


def restore_backup(backup_file, data_dir, dest_dir, tombstones=None,
                   passphrase=None) -> dict:
    """Staging restore. Live data_dir me restore refuse hai."""
    dest = Path(dest_dir).resolve()
    live = Path(data_dir).resolve()
    if dest == live or dest in live.parents:
        raise BackupConfigError(
            "restore does not happen into the live data_dir — give a separate staging "
            "folder, verify it, then stop Dot and swap by hand")
    passphrase = passphrase or read_passphrase(data_dir)
    if passphrase is None:
        raise BackupConfigError("passphrase not found")
    data = Path(backup_file).read_bytes()

    def apply_tombstones(restored_db, tombs):
        # Wired store: mu_tombstones over the restored ora.sqlite3.
        from .auth_v2 import AuthService
        from .agent_double_lock import QuotaLimiter
        from .multiuser import AuthV2AdminStore
        import sqlite3
        auth = AuthService(restored_db)
        quota = QuotaLimiter(sqlite3.connect(
            str(restored_db), check_same_thread=False))
        store = AuthV2AdminStore(auth, restored_db, quota)
        return store.apply_tombstones(tombs)

    return backup45.restore_to(
        data, passphrase, dest, tombstones=tombstones,
        tombstone_applier=apply_tombstones if tombstones else None)


class BackupScheduler:
    """Hourly check thread. Passphrase na ho to chup-chaap wait —
    status endpoint sach bolta hai, plain backup kabhi nahi."""

    def __init__(self, db_path, data_dir, backup_dir,
                 tombstones_fn=None, interval_seconds=3600):
        self.db_path, self.data_dir = Path(db_path), Path(data_dir)
        self.backup_dir = Path(backup_dir)
        self.tombstones_fn = tombstones_fn
        self.interval = interval_seconds
        self._stop = threading.Event()
        self._thread = None
        self.last_result = None
        self.last_error = None

    def tick(self, now=None) -> dict:
        try:
            tombs = self.tombstones_fn() if self.tombstones_fn else None
            self.last_result = run_backup_now(
                self.db_path, self.data_dir, self.backup_dir,
                tombstones=tombs, now=now)
            self.last_error = None
        except (BackupConfigError, Backup45Error, OSError) as e:
            self.last_result = None
            self.last_error = str(e)
        return {"result": self.last_result, "error": self.last_error}

    def start(self):
        if self._thread is not None:
            return self
        def loop():
            while not self._stop.wait(self.interval):
                self.tick()
        self._thread = threading.Thread(
            target=loop, daemon=True, name="mu-backup")
        self._thread.start()
        # Pehla check turant (PC restart ke baad aaj ka backup miss
        # na ho), par startup block na ho isliye alag thread me.
        threading.Thread(target=self.tick, daemon=True,
                         name="mu-backup-first").start()
        return self

    def stop(self):
        self._stop.set()


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="ora_dot.multiuser_backup")
    parser.add_argument("--data-dir", required=True)
    parser.add_argument("--db", default=None,
                        help="default <data_dir>/ora.sqlite3")
    parser.add_argument("--backup-dir", default=None,
                        help="default <data_dir>/backups-multiuser")
    sub = parser.add_subparsers(dest="command", required=True)
    sp = sub.add_parser("set-passphrase")
    sp.add_argument("--rotate", action="store_true")
    sub.add_parser("status")
    sub.add_parser("run")
    rt = sub.add_parser("restore-test")
    rt.add_argument("--file", required=True)
    rs = sub.add_parser("restore")
    rs.add_argument("--file", required=True)
    rs.add_argument("--to", required=True, help="staging folder")
    args = parser.parse_args(argv)
    data_dir = Path(args.data_dir)
    db_path = Path(args.db) if args.db else data_dir / "ora.sqlite3"
    backup_dir = (Path(args.backup_dir) if args.backup_dir
                  else data_dir / "backups-multiuser")
    try:
        if args.command == "set-passphrase":
            if args.rotate:
                print("WARNING: old backups will open only with the OLD passphrase. "
                      "Write the new passphrase in your password manager — "
                      "if you forget it, the backup will not open.")
                if input("Continue? type ROTATE: ").strip() != "ROTATE":
                    print("stopped", file=sys.stderr)
                    return 2
            first = getpass.getpass("Backup passphrase (12+ chars): ")
            second = getpass.getpass("Repeat passphrase: ")
            if first != second:
                print("passphrases do not match", file=sys.stderr)
                return 2
            set_passphrase(data_dir, first, rotate=args.rotate)
            print("passphrase is set (0600 file, only on this PC). "
                  "Write it in your password manager too.")
            return 0
        if args.command == "status":
            import json
            print(json.dumps(backup_status(data_dir, backup_dir),
                             indent=2))
            return 0
        if args.command == "run":
            import json
            print(json.dumps(run_backup_now(db_path, data_dir,
                                            backup_dir), indent=2,
                             default=str))
            return 0
        if args.command == "restore-test":
            passphrase = read_passphrase(data_dir) or getpass.getpass(
                "Backup passphrase: ")
            out = backup45.restore_test(
                Path(args.file).read_bytes(), passphrase)
            print(f"restore-test OK: {out['tables']}")
            return 0
        if args.command == "restore":
            out = restore_backup(args.file, data_dir, args.to)
            print(f"staging restore OK: {out}")
            print("Live swap: stop Dot, put the staging db into data_dir "
                  "by hand, start Dot, and verify.")
            return 0
    except (BackupConfigError, Backup45Error, OSError) as e:
        print(f"FAIL: {e}", file=sys.stderr)
        return 1
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
