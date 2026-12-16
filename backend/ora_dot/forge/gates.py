"""Forge gates (Self-Ability Plan v3, Phase F2): schema (P3/P12),
static scan, lint (P17), behavior probe (P1).

F3 ke darwaze (runtime_monitor.register_gate / injection_guard.
authorize_forge, PR #204) jab maujood hon to loop unhi se guzarta
hai; ye module F2 ke apne gates hain jo register_gate se PEHLE chalte
hain (lint/schema/test) aur F3 na ho to scan/probe ka fallback bhi.
Ek bhi gate fail = register nahi.
"""

from __future__ import annotations

import ast
import json
import os
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

MAX_LINES = 400
MAX_COMPLEXITY = 10

_BANNED_IMPORTS = {
    "subprocess": "subprocess shell hai — Darja1 me mana",
    "socket": "socket seedha network hai",
    "ctypes": "ctypes isolation todta hai",
    "urllib": "urllib seedha network hai",
    "http": "http seedha network hai",
    "requests": "requests seedha network hai",
    "httpx": "httpx seedha network hai",
    "ftplib": "ftplib seedha network hai",
    "smtplib": "smtplib seedha network hai",
    "importlib": "importlib dynamic import scan ko dhokha deta hai",
    "pty": "pty shell ka seedha rasta hai",
    "os": "os seedha system hai — broker se jao",
    "sys": "sys seedha system hai — broker se jao",
    "shutil": "shutil seedha file system hai",
    "pathlib": "pathlib seedha file hai — broker se jao",
}
_BANNED_CALLS = {
    "eval": "eval mana hai", "exec": "exec mana hai",
    "compile": "compile se code banana mana hai",
    "__import__": "__import__ dynamic import mana hai",
    "open": "open seedha file hai — file sirf broker se",
    "input": "input mana hai",
}
_BANNED_ATTRS = {
    "environ": "os.environ padhna mana hai",
    "system": "os.system shell hai", "popen": "popen shell hai",
    "execv": "execv process badalna mana hai",
    "execve": "execve process badalna mana hai",
    "fork": "fork process tree se bahar hai",
}


@dataclass(frozen=True)
class GateResult:
    ok: bool
    kind: str          # pass | scan_fail | probe_fail | lint_fail | ...
    detail: str = ""


# --- P3/P12 schema ----------------------------------------------------

_TYPES = {"string": str, "boolean": bool, "array": list,
          "object": dict}


def _type_ok(value, type_name) -> bool:
    if type_name == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if type_name == "number":
        return isinstance(value, (int, float)) \
            and not isinstance(value, bool)
    cls = _TYPES.get(type_name)
    return cls is not None and isinstance(value, cls)


def validate_against_schema(value, schema: dict) -> list:
    """JSON-schema (manifest subset) check. [] = theek hai."""
    errors = []
    if not isinstance(value, dict):
        return [f"expected object, got {type(value).__name__}"]
    props = schema.get("properties", {})
    for req in schema.get("required", []):
        if req not in value:
            errors.append(f"missing required field {req!r}")
    for name, val in value.items():
        prop = props.get(name)
        if prop is None:
            continue
        if not _type_ok(val, prop.get("type")):
            errors.append(
                f"field {name!r} must be {prop.get('type')}, "
                f"got {type(val).__name__}")
    return errors


def validate_output(manifest: dict, result) -> list:
    """P12: har runtime result output_schema se guzre, warna fail."""
    return validate_against_schema(result, manifest["output_schema"])


def sample_payload(schema: dict) -> dict:
    sample = {"string": "sample", "number": 1.0, "integer": 1,
              "boolean": True, "array": [], "object": {}}
    return {name: sample[prop["type"]]
            for name, prop in schema.get("properties", {}).items()}


# --- static scan gate --------------------------------------------------

def static_scan(code: str, manifest: dict) -> GateResult:
    try:
        tree = ast.parse(code)
    except SyntaxError as exc:
        return GateResult(False, "scan_fail", f"syntax: {exc.msg}")
    violations = []
    run_defs = 0
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == "run":
            run_defs += 1
        elif isinstance(node, ast.Import):
            for alias in node.names:
                root = alias.name.split(".")[0]
                if root in _BANNED_IMPORTS:
                    violations.append(
                        f"import {alias.name}: {_BANNED_IMPORTS[root]}")
        elif isinstance(node, ast.ImportFrom):
            root = (node.module or "").split(".")[0]
            if root in _BANNED_IMPORTS:
                violations.append(
                    f"from {node.module} import: {_BANNED_IMPORTS[root]}")
            for alias in node.names:
                if alias.name in _BANNED_ATTRS:
                    violations.append(f"import {alias.name}: "
                                      f"{_BANNED_ATTRS[alias.name]}")
        elif isinstance(node, ast.Call):
            func = node.func
            if isinstance(func, ast.Name) and func.id in _BANNED_CALLS:
                violations.append(f"{func.id}(): {_BANNED_CALLS[func.id]}")
            elif isinstance(func, ast.Attribute) \
                    and func.attr in _BANNED_ATTRS:
                violations.append(
                    f".{func.attr}(): {_BANNED_ATTRS[func.attr]}")
        elif isinstance(node, ast.Attribute) and node.attr == "environ":
            violations.append("os.environ: " + _BANNED_ATTRS["environ"])
    if run_defs != 1:
        violations.append(
            f"exactly one def run(payload, ctx) chahiye, {run_defs} mile")
    violations = sorted(set(violations))
    if violations:
        return GateResult(False, "scan_fail", "; ".join(violations))
    return GateResult(True, "pass", "static scan saaf")


# --- P17 lint gate ------------------------------------------------------

def _complexity(tree) -> int:
    worst = 1
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            score = 1
            for sub in ast.walk(node):
                if isinstance(sub, (ast.If, ast.For, ast.AsyncFor,
                                    ast.While, ast.ExceptHandler,
                                    ast.With, ast.AsyncWith,
                                    ast.comprehension)):
                    score += 1
                elif isinstance(sub, ast.BoolOp):
                    score += len(sub.values) - 1
            worst = max(worst, score)
    return worst


def _default_ruff_runner(source: str):
    """(returncode, output) ya None jab ruff maujood nahi."""
    exe = shutil.which("ruff")
    cmd = [exe] if exe else [sys.executable, "-m", "ruff"]
    try:
        proc = subprocess.run(
            cmd + ["check", "--stdin-filename", "skill.py", "-"],
            input=source, check=False, capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    if "No module named ruff" in (proc.stderr or ""):
        return None
    return proc.returncode, (proc.stdout + proc.stderr).strip()


def lint_gate(source: str, ruff_runner=None,
              max_lines: int = MAX_LINES,
              max_complexity: int = MAX_COMPLEXITY) -> GateResult:
    """P17: ruff saaf + <=400 lines + complexity cap. Ruff na mile to
    AST checks phir bhi gate hain aur detail me saaf likha jata hai."""
    lines = len(source.splitlines())
    if lines > max_lines:
        return GateResult(False, "lint_fail",
                          f"{lines} lines > {max_lines} lines cap (P17)")
    try:
        tree = ast.parse(source)
    except SyntaxError as exc:
        return GateResult(False, "lint_fail", f"syntax: {exc.msg}")
    complexity = _complexity(tree)
    if complexity > max_complexity:
        return GateResult(
            False, "lint_fail",
            f"complexity {complexity} > {max_complexity} cap (P17)")
    runner = ruff_runner or _default_ruff_runner
    result = runner(source)
    if result is None:
        return GateResult(True, "pass",
                          "ruff maujood nahi — AST lint pass "
                          f"({lines} lines, complexity {complexity})")
    code, output = result
    if code != 0:
        return GateResult(False, "lint_fail",
                          f"ruff fail: {output[:500]}")
    return GateResult(True, "pass",
                      f"ruff saaf, {lines} lines, "
                      f"complexity {complexity}")


# --- P1 behavior probe ---------------------------------------------------

_PROBE_RUNNER = '''
import json, sys
violations = []
def hook(event, args):
    if event.startswith(("subprocess.", "os.system", "os.exec",
                         "os.fork", "os.posix_spawn")):
        violations.append("subprocess: " + event)
    elif event.startswith(("socket.connect", "socket.getaddrinfo",
                           "socket.bind", "urllib.Request")):
        violations.append("network: " + event)
    elif event == "open":
        path = args[0] if args else ""
        # fd (int) aur stdlib/site-packages ke import-open escape
        # nahi; manifest-bahar asal file path hi violation hai.
        if isinstance(path, str) and path and \\
                not path.startswith((sys.argv[1], sys.base_prefix,
                                     sys.prefix)):
            violations.append("open manifest-bahar: " + path)
sys.addaudithook(hook)
sys.path.insert(0, sys.argv[1])
try:
    import skill
    payload = json.loads(sys.argv[2])
    result = skill.run(payload, ctx=None)
    print(json.dumps({"ok": not violations, "violations": violations,
                      "result": result}))
except Exception as exc:
    print(json.dumps({"ok": False, "violations": violations,
                      "error": type(exc).__name__ + ": " + str(exc)}))
'''


def _scrubbed_env() -> dict:
    keep = ("PATH", "LANG", "LC_ALL", "TZ", "SystemRoot", "WINDIR",
            "TEMP", "TMP", "PATHEXT", "COMSPEC")
    env = {k: os.environ[k] for k in keep if k in os.environ}
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def behavior_probe(code: str, manifest: dict,
                   timeout_s: float = 15) -> GateResult:
    """P1: skill isolated subprocess me sample payload par chalao.
    Subprocess/network/manifest-bahar open = probe FAIL. Result
    output_schema se bhi guzarta hai (P12)."""
    with tempfile.TemporaryDirectory(prefix="ora-forge-probe-") as tmp:
        base = Path(tmp)
        (base / "skill.py").write_text(code, encoding="utf-8")
        (base / "probe_runner.py").write_text(_PROBE_RUNNER,
                                              encoding="utf-8")
        payload = sample_payload(manifest["input_schema"])
        try:
            proc = subprocess.run(
                [sys.executable, "-I", str(base / "probe_runner.py"),
                 str(base), json.dumps(payload)],
                check=False, capture_output=True, text=True, timeout=timeout_s,
                cwd=tmp, env=_scrubbed_env())
        except subprocess.TimeoutExpired:
            return GateResult(False, "probe_fail",
                              f"probe timeout {timeout_s}s")
        lines = [ln for ln in proc.stdout.splitlines() if ln.strip()]
        if not lines:
            return GateResult(False, "probe_fail",
                              "probe crash: " + proc.stderr.strip()[:300])
        try:
            out = json.loads(lines[-1])
        except ValueError:
            return GateResult(False, "probe_fail",
                              "probe output samajh nahi aaya")
        if out.get("violations"):
            return GateResult(False, "probe_fail",
                              "; ".join(out["violations"]))
        if not out.get("ok"):
            return GateResult(False, "probe_fail",
                              out.get("error", "probe fail"))
        errors = validate_output(manifest, out.get("result"))
        if errors:
            return GateResult(False, "schema_fail",
                              "output_schema: " + "; ".join(errors))
        return GateResult(True, "pass", "probe saaf, output schema ok")


# --- P3 schema tests ------------------------------------------------------

def run_schema_tests(files: dict, timeout_s: float = 30) -> GateResult:
    """P3: test_skill.py mandatory hai, usme output_schema assertions
    hon, aur saare test_ functions isolated subprocess me pass hon."""
    test_src = files.get("test_skill.py", "")
    if not test_src.strip():
        return GateResult(False, "test_fail", "test_skill.py missing (P3)")
    if "output_schema" not in test_src:
        return GateResult(False, "test_fail",
                          "test_skill.py me mandatory output_schema "
                          "assertions nahi (P3)")
    with tempfile.TemporaryDirectory(prefix="ora-forge-test-") as tmp:
        base = Path(tmp)
        for name in ("skill.json", "skill.py", "test_skill.py"):
            if name in files:
                (base / name).write_text(str(files[name]),
                                         encoding="utf-8")
        runner = base / "run_tests.py"
        runner.write_text(
            "import sys, traceback\n"
            f"sys.path.insert(0, {str(base)!r})\n"
            "import test_skill\n"
            "failed = []\n"
            "for name in sorted(dir(test_skill)):\n"
            "    if name.startswith('test_'):\n"
            "        try:\n"
            "            getattr(test_skill, name)()\n"
            "        except Exception:\n"
            "            failed.append(name + ': ' + "
            "traceback.format_exc(limit=3))\n"
            "print('\\n'.join(failed))\n"
            "sys.exit(1 if failed else 0)\n", encoding="utf-8")
        try:
            proc = subprocess.run(
                [sys.executable, "-I", str(runner)],
                check=False, capture_output=True, text=True, timeout=timeout_s,
                cwd=tmp, env=_scrubbed_env())
        except subprocess.TimeoutExpired:
            return GateResult(False, "test_fail",
                              f"schema tests timeout {timeout_s}s")
        if proc.returncode != 0:
            detail = (proc.stdout + proc.stderr).strip()[:600]
            return GateResult(False, "test_fail",
                              "schema tests fail: " + detail)
        return GateResult(True, "pass", "schema tests pass (P3)")
