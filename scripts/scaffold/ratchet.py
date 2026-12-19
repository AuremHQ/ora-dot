#!/usr/bin/env python3
"""Ratchet gate: a quality count may go down, never up.

Legacy findings are frozen in .ci-baselines/<name>.txt. CI fails when the
current count is above the baseline, when the baseline is missing or
malformed (fail closed), or when pip-audit reports an id not in the known
list. Lowering a baseline is a normal reviewed change.
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]*$")
DEFAULT_DIR = Path(__file__).resolve().parents[2] / ".ci-baselines"


def _safe_name(name: str) -> str:
    if not _NAME.match(name):
        raise ValueError(f"invalid baseline name: {name!r}")
    return name


def check_count(name: str, current: int, base_dir: Path) -> tuple[bool, str]:
    path = Path(base_dir) / f"{_safe_name(name)}.txt"
    if not path.is_file():
        return False, f"{name}: baseline file missing ({path.name})"
    raw = path.read_text().strip()
    if not raw.isdigit():
        return False, f"{name}: baseline malformed ({raw[:20]!r})"
    base = int(raw)
    if current > base:
        return False, f"{name}: {current} findings > baseline {base} (new findings added)"
    if current < base:
        return True, f"{name}: {current} < baseline {base}; please lower the baseline to {current}"
    return True, f"{name}: {current} == baseline {base}"


def count_ruff(out: str) -> int:
    return sum(1 for ln in out.splitlines() if re.match(r"^\S+:\d+:\d+: ", ln))


def count_ruff_isolated(root: Path | None = None) -> int:
    """True legacy count, ignoring ruff.toml per-file-ignores.

    ruff.toml freezes the legacy findings per file so plain
    `ruff check .` in ci.yml passes and pytest runs. That must not
    become a free pass: this recount uses --isolated (no config), so
    any new finding -- even a new instance of a frozen code in the
    same file -- pushes the count above .ci-baselines/ruff.txt and
    fails. Fail closed when ruff is missing or errors unexpectedly.
    """
    exe = shutil.which("ruff")
    if exe is None:
        # CI backend job installs ruff into <root>/.venv, which is not
        # on PATH; the recount must still find it or the job dies at
        # this step and pytest never runs (run 50231004253, 32s).
        base = root or DEFAULT_DIR.parent
        for cand in (base / ".venv" / "bin" / "ruff",
                     Path(sys.executable).parent / "ruff"):
            if cand.is_file():
                exe = str(cand)
                break
    if exe is None:
        raise ValueError("ruff binary not found on PATH or in .venv")
    try:
        r = subprocess.run(
            [exe, "check", ".", "--isolated", "--no-cache",
             "--output-format", "concise"],
            cwd=root or DEFAULT_DIR.parent, capture_output=True,
            text=True, check=False, timeout=600)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ValueError(f"ruff recount failed to run: {exc}") from exc
    if r.returncode not in (0, 1):
        raise ValueError(
            f"ruff recount exit {r.returncode}: {r.stderr.strip()[:200]}")
    return count_ruff(r.stdout)


_MYPY_FATAL = re.compile(
    r"Duplicate module named|Source file found twice|INTERNAL ERROR"
    r"|^mypy: |: error: Cannot find implementation")


def count_mypy(out: str) -> int:
    """Count mypy errors. Fail closed when mypy aborted instead of checking.

    A run that dies on "Duplicate module named" prints one error line and
    checks nothing; counting it as 1 would look like a huge improvement.
    """
    for ln in out.splitlines():
        if _MYPY_FATAL.search(ln):
            raise ValueError(f"mypy did not finish checking: {ln.strip()[:120]}")
    return sum(1 for ln in out.splitlines() if ": error:" in ln)


def count_bandit(out: str) -> int:
    try:
        return len(json.loads(out)["results"])
    except (ValueError, KeyError, TypeError) as exc:
        raise ValueError("bandit output is not valid JSON") from exc


def count_pytest(out: str) -> int:
    """failed + errors from pytest's final summary line; no summary = fail closed."""
    for ln in reversed(out.splitlines()):
        if re.search(r"\b(passed|failed|errors?|skipped)\b.* in [0-9.]+s", ln):
            return sum(int(n) for n, kind in re.findall(r"(\d+) (failed|errors?)\b", ln))
    raise ValueError("no pytest summary line found")


def check_audit(out: str, base_dir: Path) -> tuple[bool, str]:
    known_file = Path(base_dir) / "pip-audit-known.txt"
    if not known_file.is_file():
        return False, "pip-audit: known-ids file missing"
    known = {ln.strip() for ln in known_file.read_text().splitlines()
             if ln.strip() and not ln.startswith("#")}
    try:
        deps = json.loads(out)["dependencies"]
        found = {v["id"] for d in deps for v in d.get("vulns", [])}
    except (ValueError, KeyError, TypeError):
        return False, "pip-audit: output is not valid JSON"
    new = sorted(found - known)
    if new:
        return False, "pip-audit: NEW vulnerabilities: " + ", ".join(new)
    return True, f"pip-audit: {len(found)} known ids, no new ones"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("count")
    c.add_argument("name")
    c.add_argument("value", type=int)
    c.add_argument("--dir", default=str(DEFAULT_DIR))
    for tool in ("ruff", "mypy", "bandit", "pytest", "audit"):
        t = sub.add_parser(tool, help=f"read {tool} output on stdin")
        t.add_argument("--dir", default=str(DEFAULT_DIR))
    a = ap.parse_args(argv)
    d = Path(a.dir)
    try:
        if a.cmd == "count":
            ok, msg = check_count(a.name, a.value, d)
        elif a.cmd == "audit":
            ok, msg = check_audit(sys.stdin.read(), d)
        elif a.cmd == "ruff":
            sys.stdin.read()  # consume pipe; count comes from recount
            ok, msg = check_count("ruff", count_ruff_isolated(), d)
        else:
            fn = {"mypy": count_mypy, "bandit": count_bandit,
                  "pytest": count_pytest}[a.cmd]
            ok, msg = check_count(a.cmd, fn(sys.stdin.read()), d)
    except ValueError as exc:
        print(f"FAIL {exc}")
        return 1
    print(("OK   " if ok else "FAIL ") + msg)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
