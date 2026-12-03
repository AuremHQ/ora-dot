"""Dot Task Suite (DTS) loader.

DTS layout (root is the ``tests/dts`` directory)::

    <root>/dev/*.json       dev tasks (authored, synthetic / typical-task)
    <root>/heldout/*.json   sealed held-out tasks (only roles "x4" / "fr")
    <root>/consent.json     Teji's consent for real-conversation tasks (D-10)

Rules enforced here (contract v1 §10, decisions D-10):
- Malformed JSON, duplicate task ids (within or across sets) or a bad
  category raise ValueError — fail loudly, never silently skip a task.
- Any task with ``source == "real-conversation"`` without
  ``<root>/consent.json`` raises PermissionError: patterns from Teji's
  real conversations need his consent first (OWED-TEJI).
- ``load_heldout`` refuses every role except "x4" and "fr" with
  PermissionError. Implementers never see the held-out set.
"""

import json
from pathlib import Path

CATEGORIES = [
    "research",
    "answers",
    "summaries",
    "drafting",
    "github_dev",
    "social_drafts",
    "media",
    "files",
    "reminders_schedules",
    "multi_step",
    "hinglish",
]

GRADING_TYPES = ("exact", "deterministic", "judge")

SOURCES = ("synthetic", "gap-report", "typical-task", "real-conversation")

ALLOWED_HELDOUT_ROLES = ("x4", "fr")


def _load_file(path):
    """Load one task file; any JSON problem is a ValueError, not a skip."""
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except json.JSONDecodeError as exc:
        raise ValueError(f"{path}: malformed JSON: {exc}") from exc
    except OSError as exc:
        raise ValueError(f"{path}: cannot be read: {exc}") from exc
    if not isinstance(data, list):
        raise ValueError(f"{path}: must hold a JSON list of tasks")  # noqa: TRY004 — contract requires ValueError for bad DTS data
    return data


def _validate_task(task, path):
    if not isinstance(task, dict):
        raise ValueError(f"{path}: task is not a JSON object: {task!r}")  # noqa: TRY004 — contract requires ValueError for bad DTS data
    task_id = task.get("id")
    if not isinstance(task_id, str) or not task_id:
        raise ValueError(f"{path}: task missing non-empty string id")
    if task.get("category") not in CATEGORIES:
        raise ValueError(
            f"{path}: task {task_id} bad category {task.get('category')!r}"
        )
    prompt = task.get("prompt")
    if not isinstance(prompt, str) or not prompt.strip():
        raise ValueError(f"{path}: task {task_id} missing non-empty prompt")
    grading = task.get("grading")
    if not isinstance(grading, dict) or grading.get("type") not in GRADING_TYPES:
        raise ValueError(
            f"{path}: task {task_id} bad grading block {grading!r}"
        )
    if task.get("source") not in SOURCES:
        raise ValueError(
            f"{path}: task {task_id} bad source {task.get('source')!r}"
        )


def _read_set(directory):
    """All tasks from every *.json file in a directory (sorted, stable)."""
    directory = Path(directory)
    tasks = []
    if not directory.is_dir():
        return tasks
    for path in sorted(directory.glob("*.json")):
        if path.name == "schema.json":
            continue
        for task in _load_file(path):
            _validate_task(task, path)
            tasks.append(task)
    return tasks


def _check_duplicates(dev, heldout):
    seen = set()
    for task in dev + heldout:
        if task["id"] in seen:
            raise ValueError(f"duplicate task id: {task['id']}")
        seen.add(task["id"])


def _check_consent(root, tasks):
    """D-10: real-conversation tasks need tests/dts/consent.json."""
    real = [t["id"] for t in tasks if t.get("source") == "real-conversation"]
    if real and not (Path(root) / "consent.json").is_file():
        raise PermissionError(
            f"{len(real)} real-conversation task(s) present but no "
            "tests/dts/consent.json from Teji — consent is OWED-TEJI"
        )


def load_dts(root):
    """Load the whole DTS: ``{"dev": [...], "heldout": [...]}``.

    Raises ValueError on malformed JSON / duplicate ids / bad category,
    PermissionError on real-conversation tasks without consent.
    """
    root = Path(root)
    dev = _read_set(root / "dev")
    heldout = _read_set(root / "heldout")
    _check_duplicates(dev, heldout)
    _check_consent(root, dev + heldout)
    return {"dev": dev, "heldout": heldout}


def load_heldout(root, role):
    """Load the sealed held-out set. Only roles "x4" and "fr" may read it.

    Every other role raises PermissionError — implementers never see
    held-out prompts, so the seal cannot leak through the loader.
    """
    if role not in ALLOWED_HELDOUT_ROLES:
        raise PermissionError(
            f"role {role!r} may not read the held-out set; "
            f"only {list(ALLOWED_HELDOUT_ROLES)} may"
        )
    root = Path(root)
    heldout = _read_set(root / "heldout")
    _check_consent(root, heldout)
    return heldout
