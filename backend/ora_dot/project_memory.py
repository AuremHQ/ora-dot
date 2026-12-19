"""Mission Phase 6 — project memory: .dot/ (2026-12-18).

Naya chat purani yaad se nahi, file se shuru hota hai:

    <root>/.dot/PROJECT.md     structure / conventions / exact
                               build-test-lint commands / decisions /
                               gotchas — auto-maintained, har
                               verified step ke baad update
    <root>/.dot/log/*.jsonl    episodic log, ek din ek file, append
    <root>/.dot/state.json     live state (Phase 0/1 schema ke keys
                               as-is rakhe jate hain, unknown keys
                               kabhi delete nahi hote)

Boot par ``boot_resume()`` teeno load karke resume point + pending
proposal deta hai — session A ke 2 task session B ko wahi milte hain
jahan A ne chhode the. Commands stale hon (package.json / Makefile /
pyproject badal gaya) to ``refresh_if_stale()`` PROJECT.md ke
commands asal files se dobara nikaal kar theek karta hai; decisions
aur gotchas (insaan/model ke likhe) refresh me kabhi nahi udte.

Stdlib only. Phase 0-5 modules se koi import nahi, takrao kam.
Hard gates / kill-switch / Sentinel switch / colours / Qwen4
untouched — ye module sirf project ki yaad rakhta hai.
"""

from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path

_SECTIONS = ("Structure", "Conventions", "Commands", "Decisions",
             "Gotchas")
_SKIP_DIRS = {".git", ".dot", "__pycache__", "node_modules", ".venv",
              "venv", "dist", "build"}


def discover_commands(root: str | Path) -> dict:
    """Asal files se exact build/test/lint commands. Guess nahi:
    jo file me hai wahi; na mile to woh key hi nahi."""
    root = Path(root)
    cmds: dict[str, str] = {}
    pkg = root / "package.json"
    if pkg.is_file():
        try:
            scripts = json.loads(pkg.read_text(encoding="utf-8")) \
                .get("scripts") or {}
        except (ValueError, OSError):
            scripts = {}
        for key, script in (("build", "build"), ("test", "test"),
                            ("lint", "lint")):
            if script in scripts:
                cmds[key] = f"npm run {script}"
    makefile = root / "Makefile"
    if makefile.is_file():
        targets = set(re.findall(r"^([A-Za-z0-9_-]+):",
                                 makefile.read_text(encoding="utf-8",
                                                    errors="replace"),
                                 flags=re.MULTILINE))
        for key in ("build", "test", "lint"):
            if key in targets and key not in cmds:
                cmds[key] = f"make {key}"
    if (root / "pyproject.toml").is_file() or \
            (root / "pytest.ini").is_file() or \
            (root / "tests").is_dir() or (root / "backend").is_dir():
        cmds.setdefault("test", "python -m pytest")
    if (root / "pyproject.toml").is_file():
        text = (root / "pyproject.toml").read_text(encoding="utf-8",
                                                   errors="replace")
        if "ruff" in text:
            cmds.setdefault("lint", "ruff check .")
        if "[build-system]" in text:
            cmds.setdefault("build", "python -m build")
    return cmds


_KEY_FILES = {"README.md", "package.json", "pyproject.toml",
              "requirements.txt", "Makefile", "pytest.ini",
              "Cargo.toml", "go.mod"}
_MAX_STRUCTURE_LINES = 40
_MAX_PROJECT_MD_BYTES = 8000


def _structure_lines(root: Path) -> list[str]:
    """Sirf khaas folder + key files, cap ke saath.

    Purana scan ghar folder ki 3,344 cheezein likh deta tha
    (75 KB, har chat me bojh, galat Node daava). Ab zyada se
    zyada 40 line: pehle folder, phir key config files. Toote
    command ke tukde ($null, 'No, 0)) naam nahi bante.
    """
    dirs, files = [], []
    for child in sorted(root.iterdir(), key=lambda p: p.name):
        name = child.name
        if name in _SKIP_DIRS or name.startswith("."):
            continue
        if not name[0].isalnum() and name[0] != "_":
            continue
        if child.is_dir():
            dirs.append(f"- {name}/")
        elif name in _KEY_FILES:
            files.append(f"- {name}")
    lines = (dirs + files)[:_MAX_STRUCTURE_LINES]
    return lines or ["- (khali)"]


def _convention_lines(root: Path) -> list[str]:
    lines = []
    if (root / "backend").is_dir():
        lines.append("- backend/ me server code, tests/ me pytest tests")
    if (root / "frontend").is_dir():
        lines.append("- frontend/ me UI code")
    if (root / "pyproject.toml").is_file():
        lines.append("- Python project: pyproject.toml asal config hai")
    if (root / "package.json").is_file():
        lines.append("- Node project: package.json ke scripts asal hain")
    return lines or ["- (abhi koi convention record nahi)"]


class ProjectMemory:
    """``<root>/.dot/`` ki yaad: PROJECT.md + log/*.jsonl + state.json."""

    def __init__(self, root: str | Path):
        self.root = Path(root)
        self.dot = self.root / ".dot"
        self.project_md = self.dot / "PROJECT.md"
        self.state_path = self.dot / "state.json"
        self.log_dir = self.dot / "log"

    # -- state.json (live) ------------------------------------------------
    def load_state(self) -> dict:
        try:
            state = json.loads(self.state_path.read_text(encoding="utf-8"))
            return state if isinstance(state, dict) else {}
        except (OSError, ValueError):
            return {}

    def save_state(self, state: dict) -> None:
        """Atomic likho; purane unknown keys caller rakhe — hum sirf
        updated_at jodte hain, kuch delete nahi karte."""
        self.dot.mkdir(parents=True, exist_ok=True)
        state = {**state, "updated_at": time.time()}
        tmp = self.state_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(state, indent=2, ensure_ascii=False),
                       encoding="utf-8")
        os.replace(tmp, self.state_path)

    # -- episodic log -------------------------------------------------------
    def append_log(self, event: dict) -> Path:
        self.log_dir.mkdir(parents=True, exist_ok=True)
        day = time.strftime("%Y-%m-%d", time.localtime())
        path = self.log_dir / f"{day}.jsonl"
        entry = {"ts": time.time(), **event}
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
        return path

    def read_log(self, limit: int = 50) -> list[dict]:
        entries: list[dict] = []
        if self.log_dir.is_dir():
            for path in sorted(self.log_dir.glob("*.jsonl")):
                for line in path.read_text(encoding="utf-8",
                                           errors="replace").splitlines():
                    try:
                        entries.append(json.loads(line))
                    except ValueError:
                        continue
        return entries[-limit:]

    # -- PROJECT.md ---------------------------------------------------------
    def _render(self, decisions: list[str], gotchas: list[str]) -> str:
        cmds = discover_commands(self.root)
        cmd_lines = [f"- {k}: `{cmds[k]}`" for k in
                     ("build", "test", "lint") if k in cmds] \
            or ["- (koi command discover nahi hua)"]
        parts = [f"# Project — {self.root.name}", "",
                 (f"Auto-maintained by Dot (Phase 6). "
                  f"Updated: {time.strftime('%Y-%m-%d %H:%M:%S')}"), ""]
        bodies = {
            "Structure": _structure_lines(self.root),
            "Conventions": _convention_lines(self.root),
            "Commands": cmd_lines,
            "Decisions": decisions or ["- (abhi koi decision record nahi)"],
            "Gotchas": gotchas or ["- (abhi koi gotcha record nahi)"],
        }
        for section in _SECTIONS:
            parts += [f"## {section}", *bodies[section], ""]
        return "\n".join(parts)

    def _existing_lines(self, section: str) -> list[str]:
        """PROJECT.md ke us section ki asal lines (placeholder chhod ke),
        taaki refresh me decisions/gotchas na udein."""
        if not self.project_md.is_file():
            return []
        text = self.project_md.read_text(encoding="utf-8",
                                         errors="replace")
        match = re.search(rf"^## {section}\n(.*?)(?=^## |\Z)", text,
                          flags=re.MULTILINE | re.DOTALL)
        if not match:
            return []
        return [ln for ln in match.group(1).strip().splitlines()
                if ln.strip() and "(abhi koi" not in ln
                and "(khali)" not in ln]

    def ensure_project_md(self) -> Path:
        self.dot.mkdir(parents=True, exist_ok=True)
        if not self.project_md.is_file():
            self.project_md.write_text(self._render([], []),
                                       encoding="utf-8")
        elif self.project_md.stat().st_size > _MAX_PROJECT_MD_BYTES:
            # Purani garbage file (ghar ki list, 75 KB) compact se
            # badlo. Decisions/gotchas bacha lo, baaki dobara banao.
            self.project_md.write_text(
                self._render(self._existing_lines("Decisions"),
                             self._existing_lines("Gotchas")),
                encoding="utf-8")
            self.append_log({"kind": "project_md_compacted"})
        return self.project_md

    def refresh_if_stale(self) -> dict:
        """Commands asal files se alag hon to PROJECT.md theek karo.
        Return sach: stale tha ya nahi, purane/naye commands kya."""
        self.ensure_project_md()
        recorded = {}
        for line in self._existing_lines("Commands"):
            m = re.match(r"- (\w+): `(.+)`", line.strip())
            if m:
                recorded[m.group(1)] = m.group(2)
        current = discover_commands(self.root)
        if recorded == current:
            return {"stale": False, "commands": current}
        self.project_md.write_text(
            self._render(self._existing_lines("Decisions"),
                         self._existing_lines("Gotchas")),
            encoding="utf-8")
        self.append_log({"kind": "project_md_refresh",
                         "old_commands": recorded,
                         "new_commands": current})
        return {"stale": True, "old_commands": recorded,
                "commands": current}

    # -- har verified step ke baad -----------------------------------------
    def record_verified_step(self, step_id: str, summary: str,
                             evidence: str = "",
                             decision: str | None = None,
                             gotcha: str | None = None) -> dict:
        """Verified step = teeno jagah update: log, state, PROJECT.md.
        Bina evidence ke 'verified' ka daava state me nahi ghusta —
        evidence khali ho to status 'reported' rehta hai, 'done' nahi."""
        self.ensure_project_md()
        state = self.load_state()
        tasks = state.setdefault("tasks", [])
        task = next((t for t in tasks if t.get("id") == step_id), None)
        if task is None:
            task = {"id": step_id, "desc": summary, "status": "pending",
                    "evidence": []}
            tasks.append(task)
        task["desc"] = summary
        if evidence:
            task.setdefault("evidence", []).append(evidence)
            task["status"] = "done"
        else:
            task["status"] = "reported"
        state["last_verified_step"] = step_id if evidence else \
            state.get("last_verified_step")
        self.save_state(state)
        self.append_log({"kind": "verified_step" if evidence
                         else "reported_step",
                         "step_id": step_id, "summary": summary,
                         "evidence": evidence})
        decisions = self._existing_lines("Decisions")
        gotchas = self._existing_lines("Gotchas")
        if decision and f"- {decision}" not in decisions:
            decisions.append(f"- {decision}")
        if gotcha and f"- {gotcha}" not in gotchas:
            gotchas.append(f"- {gotcha}")
        self.project_md.write_text(self._render(decisions, gotchas),
                                   encoding="utf-8")
        return {"step_id": step_id, "status": task["status"]}

    def set_pending_proposal(self, proposal: str | None) -> None:
        state = self.load_state()
        state["pending_proposal"] = proposal
        self.save_state(state)
        self.append_log({"kind": "pending_proposal",
                         "proposal": proposal})

    # -- naya chat boot ------------------------------------------------------
    def boot_resume(self) -> dict:
        """Naya chat: PROJECT.md + state + log load, resume point +
        pending proposal wapas. Kuch na ho to sach khali report."""
        self.ensure_project_md()
        refresh = self.refresh_if_stale()
        state = self.load_state()
        tasks = state.get("tasks") or []
        done = [t["id"] for t in tasks if t.get("status") == "done"]
        pending = [t for t in tasks if t.get("status") != "done"]
        resume = pending[0] if pending else None
        log = self.read_log(limit=5)
        lines = [f"Project: {self.root.name}",
                 f"Done tasks: {', '.join(done) if done else 'koi nahi'}",
                 f"Resume point: {resume['id'] + ' — ' + resume.get('desc', '') if resume else 'koi pending task nahi'}",
                 f"Pending proposal: {state.get('pending_proposal') or 'koi nahi'}"]
        if refresh["stale"]:
            lines.append("PROJECT.md ke commands stale the, refresh "
                         f"kiye: {refresh['commands']}")
        return {"done": done, "resume_point": resume,
                "pending_proposal": state.get("pending_proposal"),
                "commands": discover_commands(self.root),
                "commands_refreshed": refresh["stale"],
                "recent_log": log, "summary": "\n".join(lines)}
