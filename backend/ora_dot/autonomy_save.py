"""AUTONOMY PACK A1 — auto-save lane (§2) + undo/record (§5).

Task artifacts auto-save hote hain task folder me, ledger line ke saath.
Personal data (memory/note/contact) is lane se kabhi nahi — wo approval
flow (remember -> propose -> approve) me hi rehta hai. Chat replies
chat-only hain, ye lane unhe touch nahi karta.

Har auto-op se pehle snapshot (purani file ki copy), ledger entry
{op, artifact_id, snapshot_ref, time, undo_ref} secret-free (content
ledger me kabhi nahi). Undo pehle dry-run verify hota hai, phir asal
restore + verify. 24-ghante soft-undo window ke baad snapshot
hard-delete, digest prune line ke saath; retention default 7 din.

Kill-switch: A0 lane settings/kill-switch infra la rahi hai. Ye module
apna check-helper `kill_switch` callable se leta hai taaki A0 ka flag
seedha jud jaye ("sab auto band" = lane pause). Default: band nahi.
"""
from __future__ import annotations

import hashlib
import json
import re
import shutil
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

ARTIFACT_KINDS = {"report", "file", "fix", "screenshot", "output", "artifact"}
PERSONAL_KINDS = {"memory", "note", "contact", "personal"}
SOFT_UNDO_WINDOW = timedelta(hours=24)
RETENTION = timedelta(days=7)

_SAFE = re.compile(r"[^A-Za-z0-9._-]+")


class PersonalDataGatedError(Exception):
    """Personal data auto-save BANNED — approval flow hi chalega."""


class ChatOnlyError(Exception):
    """Chat reply chat window me rehta hai, auto-save nahi."""


class LanePausedError(Exception):
    """Kill-switch on hai — sab auto band."""


def _safe_name(name: str) -> str:
    cleaned = _SAFE.sub("-", Path(name).name).strip("-.")
    if not cleaned:
        raise ValueError("artifact name is empty")
    return cleaned


class AutoSaveLane:
    def __init__(
        self,
        root: Path,
        *,
        kill_switch: Callable[[], bool] | None = None,
        now: Callable[[], datetime] | None = None,
    ) -> None:
        self.root = Path(root)
        self._kill_switch = kill_switch or (lambda: False)
        self._now = now or (lambda: datetime.now(UTC))
        self._ledger_path = self.root / "autonomy-ledger.jsonl"

    # -- ledger ------------------------------------------------------
    def _append_ledger(self, entry: dict) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        with self._ledger_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")

    def ledger_entries(self) -> list[dict]:
        if not self._ledger_path.exists():
            return []
        return [
            json.loads(line)
            for line in self._ledger_path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]

    # -- §2 auto-save -------------------------------------------------
    def save_artifact(
        self, task_id: str, name: str, content: str | bytes, *, kind: str
    ) -> dict:
        if kind in PERSONAL_KINDS:
            raise PersonalDataGatedError(
                f"{kind} is personal data — auto-save banned, the approval flow applies"
            )
        if kind == "chat_reply":
            raise ChatOnlyError("chat replies are chat-only and will not be auto-saved")
        if kind not in ARTIFACT_KINDS:
            raise ValueError(f"unknown artifact kind: {kind}")
        if self._kill_switch():
            raise LanePausedError("all auto lanes are off (kill-switch)")

        data = content.encode("utf-8") if isinstance(content, str) else bytes(content)
        task_dir = self.root / "tasks" / _safe_name(task_id)
        task_dir.mkdir(parents=True, exist_ok=True)
        target = task_dir / _safe_name(name)

        artifact_id = uuid.uuid4().hex[:16]
        snapshot_ref = ""
        if target.exists():  # §5: auto-op se pehle snapshot
            snap_dir = self.root / "snapshots"
            snap_dir.mkdir(parents=True, exist_ok=True)
            snap = snap_dir / f"{artifact_id}-{target.name}"
            shutil.copyfile(target, snap)
            snapshot_ref = str(snap)

        target.write_bytes(data)
        entry = {
            "op": "auto-save",
            "artifact_id": artifact_id,
            "task_id": task_id,
            "name": target.name,
            "kind": kind,
            "path": str(target),
            "snapshot_ref": snapshot_ref,
            "sha256": hashlib.sha256(data).hexdigest(),
            "bytes": len(data),
            "time": self._now().isoformat(),
            "undo_ref": f"undo:{artifact_id}",
        }
        self._append_ledger(entry)
        return entry

    # -- §5 undo ------------------------------------------------------
    def _find(self, artifact_id: str) -> dict:
        for entry in reversed(self.ledger_entries()):
            if entry.get("artifact_id") == artifact_id and entry.get("op") == "auto-save":
                return entry
        raise KeyError(f"artifact not found: {artifact_id}")

    def undo(self, artifact_id: str, *, dry_run: bool = False) -> dict:
        entry = self._find(artifact_id)
        target = Path(entry["path"])
        snap = Path(entry["snapshot_ref"]) if entry["snapshot_ref"] else None
        # dry-run verify: undo mumkin hai ya nahi, file chhuye bina
        if snap is not None and not snap.exists():
            return {"ok": False, "verified": False, "reason": "snapshot is missing"}
        if dry_run:
            return {"ok": True, "verified": True, "dry_run": True,
                    "would_restore": str(snap) if snap else "delete"}
        if snap is not None:
            shutil.copyfile(snap, target)
            verified = hashlib.sha256(target.read_bytes()).hexdigest() == \
                hashlib.sha256(snap.read_bytes()).hexdigest()
        else:
            target.unlink(missing_ok=True)
            verified = not target.exists()
        self._append_ledger({
            "op": "undo", "artifact_id": artifact_id,
            "time": self._now().isoformat(), "verified": verified,
        })
        return {"ok": verified, "verified": verified}

    # -- reporting + prune ---------------------------------------------
    def end_report(self, task_id: str) -> dict:
        """End-report ki auto-saved list — chhupa save violation hai."""
        return {"auto_saved": [
            {"name": e["name"], "path": e["path"], "undo_ref": e["undo_ref"]}
            for e in self.ledger_entries()
            if e.get("op") == "auto-save" and e.get("task_id") == task_id
        ]}

    def prune(self, *, now: datetime | None = None) -> list[str]:
        """Soft-undo window (24h) / retention (7d) ke baad snapshot
        hard-delete + digest prune line."""
        moment = now or self._now()
        lines: list[str] = []
        for entry in self.ledger_entries():
            if entry.get("op") != "auto-save" or not entry.get("snapshot_ref"):
                continue
            snap = Path(entry["snapshot_ref"])
            if not snap.exists():
                continue
            age = moment - datetime.fromisoformat(entry["time"])
            if age > SOFT_UNDO_WINDOW:
                snap.unlink()
                lines.append(
                    f"prune: snapshot {snap.name} hard-delete "
                    f"(soft-undo window ended, age {age.days}d)"
                )
        return lines
