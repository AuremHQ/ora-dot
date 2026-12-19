"""Mission Phase 2 — deterministic verify registry (Dec 18).

The verifier is a SEPARATE pass from the executor. It never reads the
executor's self-report ("I did it", claimed/passed flags are stripped);
it re-checks reality itself with fixed, code-owned checkers. A model
cannot write a checker: an acceptance spec is plain data naming one of
the registered kinds below — unknown kinds fail, shell strings are
rejected (argv lists only), and nothing in a spec is eval'd/exec'd.

Every check writes its FULL stdout+stderr to ``.dot/verify_log/`` and
returns evidence ``{command, exit_code, path}``. A non-zero exit (or a
missing/empty/unparseable file) is ``failed`` with the exact stderr —
never "done".
"""

import configparser
import json
import subprocess
import sys
import time
import tomllib
from pathlib import Path

from . import mission_allow

# Fields an executor might use to claim success. Stripped on entry:
# the verifier's verdict comes only from running the check.
_SELF_REPORT_FIELDS = ("claimed", "passed", "done", "ok", "status",
                       "self_report", "result")


def _argv(spec, key):
    """Command from a spec: argv list of strings only, never a shell
    string (a string would let a model smuggle arbitrary shell)."""
    cmd = spec.get(key)
    if (not isinstance(cmd, (list, tuple)) or not cmd
            or not all(isinstance(c, str) and c for c in cmd)):
        raise ValueError(f"{key} must be a non-empty argv list of strings")
    return list(cmd)


def _run(cmd, cwd, timeout):
    proc = subprocess.run(cmd, cwd=str(cwd), capture_output=True,
                          text=True, timeout=timeout, check=False)
    return proc.returncode, proc.stdout, proc.stderr


def _parse_file(path):
    """Parse by suffix. Returns (obj, error_str)."""
    suffix = path.suffix.lower()
    try:
        if suffix == ".json":
            return json.loads(path.read_text(encoding="utf-8")), ""
        if suffix == ".toml":
            return tomllib.loads(path.read_text(encoding="utf-8")), ""
        if suffix in (".ini", ".cfg"):
            parser = configparser.ConfigParser()
            parser.read_string(path.read_text(encoding="utf-8"))
            return {s: dict(parser[s]) for s in parser.sections()}, ""
    except Exception as exc:  # noqa: BLE001 — parse error is the verdict, not a crash
        return None, f"{type(exc).__name__}: {exc}"
    return None, f"no parser for suffix {suffix or '(none)'}"


def _schema_error(obj, schema):
    """schema = {"required": [keys], "types": {key: "str|int|... "}}.
    Deterministic subset — no model-supplied code."""
    if not schema:
        return ""
    if not isinstance(obj, dict):
        return f"schema needs a mapping, parsed {type(obj).__name__}"
    for key in schema.get("required") or []:
        if key not in obj:
            return f"missing required key: {key}"
    type_map = {"str": str, "int": int, "float": (int, float),
                "bool": bool, "list": list, "dict": dict}
    for key, want in (schema.get("types") or {}).items():
        if want not in type_map:
            return f"unknown schema type: {want}"
        if key in obj and not isinstance(obj[key], type_map[want]):
            return (f"key {key}: want {want}, "
                    f"got {type(obj[key]).__name__}")
    return ""


# --- Registered checkers. Each returns (exit_code, stdout, stderr, cmd).
# exit_code 0 == pass. File checks use 0/1 with the reason in stderr.

def _confined(cwd, rel, cmd):
    """(path, None) when rel stays inside cwd, else (None, failure
    tuple). Scan F-16: a model-chosen path must not leave the root."""
    err = mission_allow.path_error(rel, cwd)
    if err:
        return None, (1, "", err, cmd)
    return Path(cwd) / rel, None


def _check_file(spec, cwd, timeout):
    rel = str(spec.get("path") or "")
    cmd = ["verify:file", rel]
    path, fail = _confined(cwd, rel, cmd)
    if fail:
        return fail
    if not rel or not path.is_file():
        return 1, "", f"file does not exist: {rel}", cmd
    if path.stat().st_size == 0:
        return 1, "", f"file is empty: {rel}", cmd
    schema = spec.get("schema")
    if schema:
        obj, err = _parse_file(path)
        err = err or _schema_error(obj, schema)
        if err:
            return 1, "", f"schema parse failed for {rel}: {err}", cmd
    return 0, f"exists, {path.stat().st_size} bytes: {rel}", "", cmd


def _check_config(spec, cwd, timeout):
    rel = str(spec.get("path") or "")
    cmd = ["verify:config", rel]
    path, fail = _confined(cwd, rel, cmd)
    if fail:
        return fail
    if not rel or not path.is_file():
        return 1, "", f"config does not exist: {rel}", cmd
    obj, err = _parse_file(path)
    err = err or _schema_error(obj, spec.get("schema") or {})
    if err:
        return 1, "", f"config invalid {rel}: {err}", cmd
    return 0, f"config parses and validates: {rel}", "", cmd


def _check_test_file(spec, cwd, timeout):
    rel = str(spec.get("path") or "")
    path, fail = _confined(cwd, rel, ["verify:test_file", rel])
    if fail:
        return fail
    if not rel or not path.is_file():
        return 1, "", f"test file does not exist: {rel}", \
            ["verify:test_file", rel]
    cmd = [sys.executable, "-m", "pytest", "-q", rel]
    code, out, err = _run(cmd, cwd, timeout)
    return code, out, err, cmd


def _check_commands(spec, cwd, timeout, keys):
    """Run each named argv in order; first non-zero stops the check."""
    outs, cmd_all = [], []
    for key in keys:
        if spec.get(key) is None:
            if key in ("build", "lint"):
                continue  # code_change: at least one of build/lint
            return 1, "", f"missing required command: {key}", cmd_all
        cmd = _argv(spec, key)
        cmd_all.append(cmd)
        code, out, err = _run(cmd, cwd, timeout)
        outs.append(f"$ {' '.join(cmd)}\n{out}")
        if code != 0:
            return code, "\n".join(outs), err, cmd_all
    if not cmd_all:
        return 1, "", "no command given", cmd_all
    return 0, "\n".join(outs), "", cmd_all


def _check_code_change(spec, cwd, timeout):
    # build and/or lint, then the affected tests — all must exit 0.
    if spec.get("build") is None and spec.get("lint") is None:
        return 1, "", "code_change needs a build or lint command", []
    return _check_commands(spec, cwd, timeout,
                           ("build", "lint", "tests"))


def _check_migration(spec, cwd, timeout):
    # Forward dry-run AND rollback dry-run, both must exit 0.
    return _check_commands(spec, cwd, timeout, ("forward", "rollback"))


def _check_ui_formatter(spec, cwd, timeout):
    # Formatter check command exit 0 AND (optional) diff command whose
    # output must be empty — a non-empty diff means not clean.
    code, out, err, cmds = _check_commands(spec, cwd, timeout,
                                           ("formatter",))
    if code != 0 or spec.get("diff") is None:
        return code, out, err, cmds
    cmd = _argv(spec, "diff")
    dcode, dout, derr = _run(cmd, cwd, timeout)
    if dcode != 0:
        return dcode, out + dout, derr, cmds + [cmd]
    if dout.strip():
        return 1, out + dout, "formatter diff is not clean:\n" + dout, \
            cmds + [cmd]
    return 0, out + dout, "", cmds + [cmd]


REGISTRY = {
    "file": _check_file,
    "test_file": _check_test_file,
    "code_change": _check_code_change,
    "migration": _check_migration,
    "config": _check_config,
    "ui_formatter": _check_ui_formatter,
}


def verify_one(spec, cwd, log_dir=None, timeout=600):
    """Run ONE acceptance spec as an independent verifier pass.

    Returns {id, kind, status: passed|failed, exit_code, stderr,
    evidence: {command, exit_code, path}} where path is the full
    output log under .dot/verify_log/.
    """
    cwd = Path(cwd)
    spec = {k: v for k, v in dict(spec or {}).items()
            if k not in _SELF_REPORT_FIELDS}
    check_id = str(spec.get("id") or spec.get("path") or "check")
    kind = str(spec.get("kind") or "")
    checker = REGISTRY.get(kind)
    if checker is None:
        code, out, err, cmd = 1, "", (
            f"unknown verify kind: {kind!r} "
            f"(registered: {', '.join(sorted(REGISTRY))})"), []
    else:
        try:
            code, out, err, cmd = checker(spec, cwd, timeout)
        except subprocess.TimeoutExpired as exc:
            code, out, err, cmd = 124, exc.stdout or "", \
                f"timeout after {timeout}s", []
        except Exception as exc:  # noqa: BLE001 — bad spec == failed, never done
            code, out, err, cmd = 1, "", f"{type(exc).__name__}: {exc}", []
    log_dir = Path(log_dir) if log_dir else cwd / ".dot" / "verify_log"
    log_dir.mkdir(parents=True, exist_ok=True)
    safe = "".join(c if c.isalnum() or c in "-_" else "_"
                   for c in check_id)[:80]
    log_path = log_dir / f"{int(time.time() * 1000)}-{safe}.log"
    log_path.write_text(
        f"id: {check_id}\nkind: {kind}\ncommand: {cmd}\n"
        f"exit_code: {code}\n--- stdout ---\n{out}\n"
        f"--- stderr ---\n{err}\n", encoding="utf-8")
    return {
        "id": check_id, "kind": kind,
        "status": "passed" if code == 0 else "failed",
        "exit_code": code, "stderr": err,
        "evidence": {"command": cmd, "exit_code": code,
                     "path": str(log_path)},
    }


def verify_acceptance(specs, cwd, log_dir=None, timeout=600):
    """Verify every acceptance spec. Empty list never passes: a task
    with no acceptance criteria has nothing proven."""
    specs = list(specs or [])
    if not specs:
        return {"status": "failed", "results": [],
                "reason": "no acceptance criteria to verify"}
    results = [verify_one(s, cwd, log_dir, timeout) for s in specs]
    failed = [r for r in results if r["status"] != "passed"]
    return {"status": "failed" if failed else "passed",
            "results": results,
            "reason": ("; ".join(f"{r['id']}: {r['stderr'].strip()[:200]}"
                                 for r in failed))}
