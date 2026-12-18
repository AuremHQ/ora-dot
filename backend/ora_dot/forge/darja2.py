"""Darja 2 write/transform skills + code-diff approval card.

Self-Ability Plan v3, Phase F4. Two hard mechanisms live here:

- P9 approval saaf: Darja 2 (medium, local write/transform) and
  Darja 3 (high, outside world) ALWAYS need Teji's GO. No mode,
  no test result, no scan pass lowers that. Darja 1 (low, read)
  may auto-register elsewhere (F2); this module never approves it
  on Teji's behalf either — it only builds cards.
- P2 code-diff approval: the card carries plain description +
  asal code diff + scan report + test output + lint output.
  Diff ke bina approve nahi hoga — ``can_approve`` is False and
  ``approve`` raises. Description-only approval can never pass
  code through, and a failed/missing scan, test or lint blocks
  approval the same way.

Registration is a separate step after approval
(``register_approved``); an unapproved card registers nothing.
"""

import ast
import difflib

from .manifest import validate_manifest

DARJA = {"low": 1, "medium": 2, "high": 3}

# Static scan floor for forged write skills. The behavior probe
# (P1, F1.5/F3) is the runtime half; this is the cheap static half
# shown on the card. A write skill talks to the broker via ctx —
# it never spawns, sockets, or evals on its own.
_BANNED_IMPORTS = frozenset({
    "subprocess", "socket", "ctypes", "multiprocessing",
    "pty", "telnetlib", "ftplib", "smtplib",
})
_BANNED_CALLS = frozenset({"eval", "exec", "compile", "__import__"})


class ApprovalError(ValueError):
    """Card cannot be approved (no diff, failed check, wrong approver)."""


def darja_of(risk_class: str) -> int:
    if risk_class not in DARJA:
        raise ApprovalError(f"unknown risk_class {risk_class!r}")
    return DARJA[risk_class]


def requires_teji_go(risk_class: str) -> bool:
    """P9: Darja 2/3 = Teji GO hamesha."""
    return darja_of(risk_class) >= 2


def make_code_diff(previous_code: str, code: str,
                   filename: str = "skill.py") -> str:
    """Unified diff of asal code. Identical/empty code = empty diff,
    which blocks approval (P2)."""
    if not code or code == previous_code:
        return ""
    diff = difflib.unified_diff(
        (previous_code or "").splitlines(keepends=True),
        code.splitlines(keepends=True),
        fromfile=f"a/{filename}", tofile=f"b/{filename}")
    return "".join(diff)


def scan_code(code: str) -> dict:
    """Static scan shown on the card: banned imports/calls = fail."""
    try:
        tree = ast.parse(code or "")
    except SyntaxError as exc:
        return {"status": "fail", "output": f"syntax error: {exc.msg}"}
    problems = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.split(".")[0] in _BANNED_IMPORTS:
                    problems.append(f"banned import {alias.name}")
        elif isinstance(node, ast.ImportFrom):
            if (node.module or "").split(".")[0] in _BANNED_IMPORTS:
                problems.append(f"banned import {node.module}")
        elif isinstance(node, ast.Call):
            func = node.func
            name = func.id if isinstance(func, ast.Name) else \
                func.attr if isinstance(func, ast.Attribute) else ""
            if name in _BANNED_CALLS:
                problems.append(f"banned call {name}()")
            if name in ("system", "popen") and isinstance(
                    func, ast.Attribute) and isinstance(
                    func.value, ast.Name) and func.value.id == "os":
                problems.append(f"banned call os.{name}()")
    if problems:
        return {"status": "fail", "output": "; ".join(sorted(set(problems)))}
    return {"status": "pass", "output": "no banned imports or calls"}


def lint_code(code: str) -> dict:
    """Lint floor: parses, exactly one ``run`` entry (template shape)."""
    try:
        tree = ast.parse(code or "")
    except SyntaxError as exc:
        return {"status": "fail", "output": f"syntax error: {exc.msg}"}
    entries = [n.name for n in tree.body
               if isinstance(n, ast.FunctionDef) and n.name == "run"]
    if len(entries) != 1:
        return {"status": "fail",
                "output": f"exactly one def run(...) required, "
                          f"found {len(entries)}"}
    return {"status": "pass", "output": "parses, one run() entry"}


def _check_ok(check) -> bool:
    return isinstance(check, dict) and check.get("status") == "pass"


def build_approval_card(manifest_data, code: str, previous_code: str = "",
                        scan=None, test=None, lint=None) -> dict:
    """P2 card: description + asal diff + scan + test + lint.

    ``can_approve`` is the whole gate in one bool the UI binds to:
    Darja 2/3 needs a non-empty diff AND scan/test/lint all pass.
    """
    manifest = validate_manifest(manifest_data)
    diff = make_code_diff(previous_code or "", code or "")
    blockers = []
    if requires_teji_go(manifest["risk_class"]) and not diff:
        blockers.append("code diff missing — no approval without a diff (P2)")
    for label, check in (("scan", scan), ("test", test), ("lint", lint)):
        if not _check_ok(check):
            blockers.append(f"{label} not pass")
    return {
        "kind": "forged_skill_approval",
        "name": manifest["name"],
        "version": manifest["version"],
        "description": manifest["description"],
        "risk_class": manifest["risk_class"],
        "darja": darja_of(manifest["risk_class"]),
        "requires_teji_go": requires_teji_go(manifest["risk_class"]),
        "permissions": manifest["permissions"],
        "dependencies": manifest["dependencies"],
        "diff": diff,
        "scan_report": scan or {"status": "pending", "output": ""},
        "test_output": test or {"status": "pending", "output": ""},
        "lint_output": lint or {"status": "pending", "output": ""},
        "can_approve": not blockers,
        "blockers": blockers,
        "approved": False,
        "manifest": manifest,
    }


def approve(card: dict, approver: str) -> dict:
    """Teji's GO on a P2 card. Anything else raises ApprovalError."""
    if not card.get("can_approve"):
        raise ApprovalError(
            "cannot approve: " + "; ".join(card.get("blockers") or
                                           ["card not approvable"]))
    if card.get("requires_teji_go") and approver != "teji":
        raise ApprovalError(
            "Darja 2/3 always needs Teji's GO (P9); "
            f"{approver!r} cannot approve")
    return {**card, "approved": True, "approved_by": approver}


def register_approved(registry, card: dict) -> dict:
    """Register only an approved card; unapproved registers nothing."""
    if not card.get("approved"):
        raise ApprovalError("skill not approved — it will not be registered")
    entry = registry.register(card["manifest"])
    for kind, check in (("scan", card["scan_report"]),
                        ("test", card["test_output"]),
                        ("lint", card["lint_output"])):
        if _check_ok(check):
            entry = registry.set_status(entry["name"], kind, "pass")
    return entry
