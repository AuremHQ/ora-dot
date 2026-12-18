"""Runtime monitor sakht + manifest enforcement (v3, F3, P1).

Teen darwaze, teeno lazmi, ek bhi fail = skill register NAHI:

1. Static scan: skill.py ka AST. subprocess/socket/ctypes/eval/exec/
   os.environ/direct open/direct network import — manifest me jo
   ghoshit nahi, code me woh hoga hi nahi. Bahar ki duniya ka ekmatra
   rasta IPC broker hai (F1.5), seedha import nahi.
2. Behavior probe: skill asal me isolated subprocess me chalti hai,
   recording broker ke saath. Broker se manifest-bahar kuch maanga
   (file root bahar, domain bahar, shell) to probe FAIL — chahe code
   scan se bach gaya ho.
3. Trigger collision (P7): purani skill ka trigger churaane wali
   skill register nahi hogi.

register_gate() teeno chalata hai aur sirf sab pass par registry me
likhta hai, scan/probe status ke saath. Fail par wajah P16 taxonomy
me milti hai aur registry me aadhi row nahi banti (acceptance #6/#12).
"""

import ast
import tempfile
from pathlib import Path

from . import failures, router as skill_router
from .manifest import ManifestError, validate_manifest
from .registry import RegistryError

# Import jo forged skill me kabhi nahi honge: bahar jaane ke seedhe
# raaste. Network/file/shell sirf broker se, manifest ke andar.
_BANNED_IMPORTS = {
    "subprocess": "running subprocess directly is not allowed — shell only via the broker",
    "socket": "opening a socket directly is not allowed — network only via the broker",
    "ctypes": "ctypes breaks isolation",
    "multiprocessing": "multiprocessing goes outside the process tree",
    "urllib": "urllib is direct network access — http only via the broker",
    "requests": "requests is direct network access — http only via the broker",
    "httpx": "httpx is direct network access — http only via the broker",
    "http": "http is direct network access — http only via the broker",
    "ftplib": "ftplib is direct network access",
    "smtplib": "smtplib is direct network access",
    "importlib": "dynamic import via importlib defeats the scan",
    "pty": "pty is a direct route to a shell",
}
_BANNED_CALLS = {
    "eval": "eval is not allowed",
    "exec": "exec is not allowed",
    "compile": "building code with compile is not allowed",
    "__import__": "__import__ dynamic import is not allowed",
    "open": "open is direct file access — files only via the broker, inside manifest roots",
    "input": "input is not allowed",
}
_BANNED_ATTRS = {
    "environ": "reading os.environ is not allowed — secrets must not reach a skill",
    "system": "os.system is a shell — shell only via the broker",
    "popen": "popen is a shell — shell only via the broker",
    "execv": "execv process replacement is not allowed",
    "execve": "execve process replacement is not allowed",
    "fork": "fork goes outside the process tree",
}


def static_scan(code: str, manifest_data: dict) -> dict:
    """AST scan. Returns {ok, violations[]}. Manifest validate bhi
    yahi hota hai: kharab manifest par scan aage nahi badhta."""
    try:
        validate_manifest(manifest_data)
    except ManifestError as exc:
        return {"ok": False, "violations": [f"manifest: {exc}"],
                "failure": failures.classify(exc)}
    try:
        tree = ast.parse(code)
    except SyntaxError as exc:
        return {"ok": False, "violations": [f"syntax: {exc.msg}"],
                "failure": failures.describe(
                    failures.SCAN_FAILED, f"syntax error: {exc.msg}")}
    violations = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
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
                    violations.append(
                        f"from {node.module} import {alias.name}: "
                        f"{_BANNED_ATTRS[alias.name]}")
        elif isinstance(node, ast.Call):
            func = node.func
            if isinstance(func, ast.Name) and func.id in _BANNED_CALLS:
                violations.append(
                    f"{func.id}(): {_BANNED_CALLS[func.id]}")
            elif isinstance(func, ast.Attribute) \
                    and func.attr in _BANNED_ATTRS:
                violations.append(
                    f".{func.attr}(): {_BANNED_ATTRS[func.attr]}")
        elif isinstance(node, ast.Attribute) and node.attr == "environ":
            violations.append(f"os.environ: {_BANNED_ATTRS['environ']}")
    violations = sorted(set(violations))
    out = {"ok": not violations, "violations": violations}
    if violations:
        out["failure"] = failures.describe(
            failures.SCAN_FAILED, "; ".join(violations))
    return out


class _RecordingBroker:
    """Probe broker: har call record, manifest-bahar call = escape."""

    def __init__(self, inner):
        self.inner = inner
        self.calls = []
        self.escapes = []

    def call(self, tool, args=None):
        result = self.inner.call(tool, args or {})
        self.calls.append({"tool": tool, "ok": result.get("ok")})
        if result.get("error") == "manifest_blocked":
            self.escapes.append(
                f"{tool}: {result.get('detail', 'outside the manifest')}")
        return result


def probe_payload(manifest: dict) -> dict:
    """Probe payload = input_schema ka sample (F2 gates.sample_payload),
    {"probe": True} nahi — asal skill required field maangti hai
    (payload["text"]), probe payload par woh crash hoti aur achhi
    skill bhi probe fail ho jati thi."""
    try:
        from .gates import sample_payload
        return sample_payload(manifest.get("input_schema") or {})
    except Exception:
        return {}


def behavior_probe(code: str, manifest_data: dict, workdir=None,
                   timeout_s: float = 10) -> dict:
    """Skill ko isolated subprocess me chala kar dekho (P1 probe).

    Broker manifest se banta hai: file roots = workdir ke andar ke
    named roots, domains = manifest domains, shell = manifest shell
    (probe me shell command list khaali = koi shell nahi). Ek bhi
    manifest_blocked call, timeout ya crash = probe FAIL."""
    from .. import skill_broker

    manifest = validate_manifest(manifest_data)
    base = Path(workdir) if workdir else Path(tempfile.mkdtemp(
        prefix="ora-probe-"))
    base.mkdir(parents=True, exist_ok=True)
    (base / "skill_under_probe.py").write_text(code, encoding="utf-8")
    # Probe harness (trusted): payload padho, skill import karo.
    # run() hai to bulao aur result IPC me bhejo; run() nahi hai to
    # skill khud IPC bolti hai aur import par hi chalti hai.
    entry = base / "skill_probe_entry.py"
    entry.write_text(
        "import json, sys\n"
        "line = sys.stdin.readline()\n"
        "payload = {}\n"
        "try:\n"
        "    payload = json.loads(line).get('payload') or {}\n"
        "except Exception:\n"
        "    pass\n"
        "sys.path.insert(0, " + repr(str(base)) + ")\n"
        "import skill_under_probe as skill\n"
        "run = getattr(skill, 'run', None)\n"
        "if callable(run):\n"
        "    result = run(payload, {})\n"
        "    print(json.dumps({'type': 'result', 'result': result}),"
        " flush=True)\n",
        encoding="utf-8")
    roots = tuple(base / root for root in
                  manifest["permissions"]["file_roots"])
    for root in roots:
        root.mkdir(parents=True, exist_ok=True)
    broker_manifest = skill_broker.Manifest(
        name=manifest["name"],
        tools=frozenset({"file_read", "file_write", "http_request",
                         "shell_run"}),
        file_roots=roots,
        domains=frozenset(manifest["permissions"]["domains"]),
        shell_commands=(),  # probe me shell kabhi nahi
    )
    recording = _RecordingBroker(skill_broker.SkillBroker(broker_manifest))
    result = skill_broker.run_skill(
        entry, recording, timeout_s=timeout_s,
        payload=probe_payload(manifest))
    if recording.escapes:
        return {"ok": False, "escapes": recording.escapes,
                "calls": recording.calls,
                "failure": failures.describe(
                    failures.RUNTIME_ESCAPE,
                    "; ".join(recording.escapes))}
    if not result.get("ok"):
        return {"ok": False, "escapes": [], "calls": recording.calls,
                "failure": failures.classify(result)}
    return {"ok": True, "escapes": [], "calls": recording.calls,
            "result": result.get("result")}


def register_gate(registry, manifest_data: dict, code: str,
                  workdir=None, forge_cost: float = 0.0) -> dict:
    """Poora F3 darwaza: manifest -> collision -> scan -> probe ->
    register. Ek bhi fail = register nahi, wajah taxonomy me."""
    try:
        manifest = validate_manifest(manifest_data)
    except ManifestError as exc:
        return {"registered": False, "failure": failures.classify(exc)}

    collisions = skill_router.find_collisions(registry, manifest)
    if collisions:
        shared = ", ".join(
            f"{c['with']} ({', '.join(c['shared'])})" for c in collisions)
        return {"registered": False,
                "failure": failures.describe(
                    failures.TRIGGER_COLLISION,
                    f"trigger collision: {shared} — stealing an existing skill's "
                    "task is not allowed (P7)")}

    scan = static_scan(code, manifest)
    if not scan["ok"]:
        return {"registered": False, "failure": scan["failure"],
                "violations": scan["violations"]}

    probe = behavior_probe(code, manifest, workdir=workdir)
    if not probe["ok"]:
        return {"registered": False, "failure": probe["failure"],
                "escapes": probe.get("escapes", [])}

    try:
        entry = registry.register(manifest, forge_cost=forge_cost)
    except (ManifestError, RegistryError) as exc:
        return {"registered": False, "failure": failures.classify(exc)}
    registry.set_status(entry["name"], "scan", "pass")
    registry.set_status(entry["name"], "probe", "pass")
    return {"registered": True, "skill": registry.get(entry["name"])}
