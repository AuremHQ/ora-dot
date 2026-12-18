"""Gap3 (2026-12-17): queued resume item chupchaap hamesha atka na rahe.

Dot report: item resume-d502314cbd5c 2026-12-16 22:50 se queued,
attempts 0, last_error null — koi expiry/alarm nahi tha. Aur poll
loop scheduler_enabled ke andar tha: scheduler band = resume kabhi
drain nahi, par enqueue hota rehta tha.
"""

import json
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import offline_resume as orr


def _queue(tmp_path):
    return orr.ResumeQueue(tmp_path / "offline_resume_queue.json",
                           retry_delay_s=0)


def _age_item(q, item_id, hours):
    items = q.list()
    for i in items:
        if i["id"] == item_id:
            i["created_at"] = (
                datetime.now(UTC) - timedelta(hours=hours)).isoformat()
    q.path.write_text(json.dumps({"items": items}), encoding="utf-8")


def test_stale_queued_item_expires_with_reason_not_silent(tmp_path):
    q = _queue(tmp_path)
    item = q.enqueue(task="purana kaam", conversation_id="c1")
    _age_item(q, item["id"], hours=25)
    # Claim try: stale item run NAHI hoga, failed + reason likha hoga.
    assert q.claim_next() is None
    got = q.get(item["id"])
    assert got["status"] == "failed"
    assert got["last_error"] and "stale" in got["last_error"]


def test_stale_approval_blocked_item_also_expires(tmp_path):
    q = _queue(tmp_path)
    item = q.enqueue(task="approval wala kaam", conversation_id="c1",
                     approval_required=True)
    _age_item(q, item["id"], hours=49)
    assert q.claim_next() is None
    got = q.get(item["id"])
    assert got["status"] == "failed"
    assert "stale" in (got["last_error"] or "")


def test_fresh_queued_item_still_claims_normally(tmp_path):
    q = _queue(tmp_path)
    item = q.enqueue(task="naya kaam", conversation_id="c1")
    claimed = q.claim_next()
    assert claimed is not None and claimed["id"] == item["id"]
    assert claimed["attempts"] == 1


def test_poll_loop_not_gated_by_scheduler_flag():
    main_py = (Path(__file__).resolve().parents[1]
               / "backend" / "ora_dot" / "main.py").read_text(
                   encoding="utf-8")
    lines = main_py.splitlines()
    start_idx = next(i for i, ln in enumerate(lines)
                     if "offline_resume.start_poll_loop" in ln)
    # start_poll_loop scheduler_enabled block ke andar NAHI hona chahiye:
    # uski indent scheduler block wali (12) se kam, lifespan level (8).
    indent = len(lines[start_idx]) - len(lines[start_idx].lstrip())
    assert indent <= 8, (
        f"start_poll_loop indent {indent} — scheduler gate ke andar hai")
