"""Mission Phase 0+1 — chat path ke minimal hooks (2026-12-18).

agent.py ko haath nahi lagaya (dusri lane wahan kaam kar rahi hai).
Chat path ko sirf ye teen hook call karne hain, har ek 1-2 line:

    from . import mission_hooks
    # naye chat boot par (ek baar per session):
    report = mission_hooks.boot_hook(workdir, grounding)
    # reply bhejne se pehle (claim_guard ke saath):
    reply, blocked = mission_hooks.reply_gate_hook(reply, grounding)
    # user "dot status" bole to (model call se pehle):
    status = mission_hooks.status_hook(message, workdir)
    if status is not None: reply = status   # state.json se, model se nahi

CLI bhi hai: ``python -m ora_dot.mission_hooks status|survey <root>``

Hooks kabhi raise nahi karte chat path me — fail ho to exact error
text wapas, invented sach kabhi nahi. Hard gates / kill-switch /
Sentinel switch untouched.
"""

from __future__ import annotations

import sys
from pathlib import Path

from .grounding import SessionGrounding, render_repo_report, survey_repo
from .mission_state import MissionStateError, StateStore, render_status

STATUS_COMMANDS = ("dot status", "/dot status", "mission status",
                   "/mission status")

_surveyed_sessions: set[tuple[str, str]] = set()


def boot_hook(root: str | Path,
              grounding: SessionGrounding) -> str | None:
    """Naye chat boot par repo survey (per session ek baar).

    Dusri baar same session me None (survey dobara nahi). Fail par
    exact stderr wala report — "folders khali" kabhi nahi.
    """
    key = (grounding.session_id, str(root))
    if key in _surveyed_sessions:
        return None
    _surveyed_sessions.add(key)
    try:
        return render_repo_report(survey_repo(root, grounding))
    except Exception as exc:  # noqa: BLE001 - chat path kabhi crash nahi
        return (f"Repo survey fail hua. Exact error: "
                f"{type(exc).__name__}: {exc}")


def reply_gate_hook(reply: str,
                    grounding: SessionGrounding) -> tuple[str, list[dict]]:
    """Bina citation wala filesystem/test/build daava block karo."""
    try:
        return grounding.gate_reply(reply)
    except Exception:  # noqa: BLE001 - gate fail = reply as-is
        return reply, []


def status_hook(message: str, root: str | Path) -> str | None:
    """'dot status' -> state.json se render; warna None (normal chat)."""
    if (message or "").strip().lower() not in STATUS_COMMANDS:
        return None
    try:
        return render_status(StateStore(root).load())
    except MissionStateError as exc:
        return f"Mission status padh nahi paya: {exc}"


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) != 2 or args[0] not in ("status", "survey"):
        print("usage: python -m ora_dot.mission_hooks "
              "status|survey <root>", file=sys.stderr)
        return 2
    command, root = args
    if command == "survey":
        print(boot_hook(root, SessionGrounding()))
        return 0
    try:
        print(render_status(StateStore(root).load()))
        return 0
    except MissionStateError as exc:
        print(f"Mission status padh nahi paya: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
