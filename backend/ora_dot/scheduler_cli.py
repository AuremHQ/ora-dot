"""Headless runner for scheduled tasks (v2 item 7.3).

The command Windows Task Scheduler runs when Dot is closed (or the
PC was asleep and the trigger woke it):

    python -m ora_dot.scheduler_cli --task <id>   run one task now
    python -m ora_dot.scheduler_cli --due          run every due task

It loads the same Settings / database / Ollama adapter as the app,
runs the task(s) through scheduler.run_task — so the same gates and
the same draft rule (7.10) apply — prints one JSON summary line,
and exits. Exit code 0 when every run finished (even a run the
model failed is a finished run — its failure is recorded on the
task); exit code 1 only when the runner itself could not start
(bad arguments, no such task, no database).

It never starts the app, the loop, or a server, and it forces the
in-app scheduler off (ORA_DOT_SCHEDULER=0) so a stray loop cannot
start beside it. Works on Linux too — cron can call the same
command — which is how the VM tests it.
"""

import argparse
import asyncio
import json
import os
import sys

os.environ["ORA_DOT_SCHEDULER"] = "0"


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="Run ORA Dot scheduled tasks once, headlessly.")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--task", type=int, metavar="ID",
                       help="run one scheduled task by id")
    group.add_argument("--due", action="store_true",
                       help="run every task that is due right now")
    parser.add_argument("--data-dir", default=None,
                        help="data dir holding ora.sqlite3 "
                             "(default: ORA_DOT_DATA_DIR or <repo>/data)")
    args = parser.parse_args(argv)

    if args.data_dir:
        os.environ["ORA_DOT_DATA_DIR"] = args.data_dir

    from . import scheduler
    from .config import Settings
    from .database import Database
    from .models import OllamaAdapter

    settings = Settings.from_env()
    db = Database(settings.db_path)
    adapter = OllamaAdapter(settings)

    async def _run() -> dict:
        if args.task is not None:
            task = scheduler.get_task(db, args.task)
            if task is None:
                return {"ok": False,
                        "error": f"task {args.task} not found"}
            if not task["enabled"]:
                return {"ok": False,
                        "error": f"task {args.task} is disabled"}
            result = await scheduler.run_task(
                db, settings, adapter, task,
                skill_registry=None, actor="schedule")
            return {"ok": True, "ran": [task["id"]],
                    "results": {str(task["id"]): result.get("status")},
                    "draft_ids": [result.get("draft_id")]
                    if result.get("draft_id") else []}
        results = await scheduler.run_due_tasks(
            db, settings, adapter, skill_registry=None)
        return {"ok": True, "ran": len(results),
                "results": [r.get("status") for r in results],
                "draft_ids": [r.get("draft_id") for r in results
                              if r.get("draft_id")]}

    try:
        summary = asyncio.run(_run())
    except Exception as e:  # noqa: BLE001 — the runner must print, not crash
        print(json.dumps({"ok": False, "error": str(e)}))
        return 1
    print(json.dumps(summary, default=str))
    return 0 if summary.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
