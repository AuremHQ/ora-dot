"""Read-only list of saved goals for the Goals page (Sidebar v3, 2a).

Reads ``<data>/goals/<goal_id>/goal.json`` + ``goal-state.json``. It
never writes. A folder name that is not a valid goal id, a symlink that
leaves the goals folder, or a half-written / corrupt file is skipped —
one bad goal never hides the others. Text is masked and cut."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

from . import goal_runner, guard

_MAX_LIMIT = 100
_TITLE = 300
_TEXT = 500


def _clip(settings, value, n: int) -> str:
    if value is None:
        return ""
    return guard.mask_secrets(settings, str(value))[:n]


def _read(path: Path):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _num(d, key, default=0):
    v = d.get(key) if isinstance(d, dict) else None
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) else default


def list_goals(settings, limit: int = 30) -> list[dict]:
    limit = max(1, min(int(limit), _MAX_LIMIT))
    base = (Path(settings.data_dir) / "goals").resolve()
    if not base.is_dir():
        return []
    active = goal_runner.active_goal_id()
    rows: list[tuple[float, dict]] = []
    for d in base.iterdir():
        try:
            gid = d.name
            if not goal_runner._ID_RE.match(gid):
                continue
            real = d.resolve()
            if base not in real.parents:
                continue  # a symlink pointing out of the goals folder
            state_f = real / "goal-state.json"
            state = _read(state_f)
            goal = _read(real / "goal.json")
            if state is None or goal is None:
                continue
            steps = goal.get("steps")
            budget = goal.get("budget") if isinstance(goal.get("budget"), dict) else {}
            used = state.get("budget_used") if isinstance(state.get("budget_used"), dict) else {}
            mtime = state_f.stat().st_mtime
            status = str(state.get("status") or "")[:20]
            rows.append((mtime, {
                "goal_id": gid,
                "title": _clip(settings, goal.get("goal"), _TITLE),
                "status": status,
                "current_step": int(_num(state, "current_step")),
                "steps_total": len(steps) if isinstance(steps, list) else 0,
                "budget": {k: _num(budget, k) for k in
                           ("max_steps", "max_minutes", "max_questions")},
                "budget_used": {k: _num(used, k) for k in
                                ("steps", "minutes", "questions")},
                "paused_reason": _clip(settings, state.get("paused_reason"), _TEXT) or None,
                "question": _clip(settings, state.get("question"), _TEXT) or None,
                "fail_reason": _clip(settings, state.get("fail_reason"), _TEXT) or None,
                "active": gid == active,
                # "running" on disk with nothing live = the app died mid-goal.
                "interrupted": status == "running" and gid != active,
                "updated_at": datetime.fromtimestamp(mtime, UTC).isoformat(),
            }))
        except (OSError, ValueError, TypeError):
            continue
    rows.sort(key=lambda r: r[0], reverse=True)
    return [r[1] for r in rows[:limit]]
