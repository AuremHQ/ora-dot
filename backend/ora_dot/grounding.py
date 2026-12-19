"""Mission Phase 0 — grounding: citation bina claim nahi (2026-12-18).

Har filesystem / test / build claim ke peeche isi session ka ek
citation object hona chahiye: path + command + exit_code (+ session_id
+ ts). Citation nahi, ya dusre session ka hai, ya claim wala path
citation se match nahi karta — gate claim ko BLOCK karta hai (sentence
rewrite ho jati hai, sach likha jata hai: verify nahi hua).

Naye chat ke boot par repo survey: root listing, key configs,
test/build/lint command discovery, git status -> ``.dot/repo_map.json``.
Survey fail ho to exact stderr record hota hai — "folders khali" jaisa
invented conclusion kabhi nahi banta: error alag field me, listing
alag, aur report error ko as-is dikhati hai.

Stdlib only. Koi download nahi, koi colour/UI change nahi, hard gates
aur kill-switch untouched — ye module sirf sach check karta hai.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import time
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path

CITATION_KINDS = ("filesystem", "test", "build", "git", "survey")

# Key config files survey dhoondhta hai (root + ek level neeche ke
# common subdirs, e.g. backend/pyproject.toml).
KEY_CONFIGS = (
    "pyproject.toml", "setup.cfg", "setup.py", "pytest.ini", "tox.ini",
    "requirements.txt", "package.json", "tsconfig.json", "Cargo.toml",
    "go.mod", "Makefile", "makefile", "Dockerfile", "docker-compose.yml",
    ".github/workflows", "README.md",
)
_CONFIG_SUBDIRS = ("", "backend", "frontend", "server", "app")


@dataclass
class Citation:
    """Ek verified fact ka saboot — isi session me chala hua command."""

    kind: str            # filesystem | test | build | git | survey
    path: str            # jis path ke baare me claim hai
    command: str         # jo command asal me chala
    exit_code: int       # uska exit code
    session_id: str      # kis session me chala
    ts: float = field(default_factory=time.time)
    detail: str = ""     # chhota sach (bytes, counts) — kabhi invented nahi

    def validate(self, session_id: str | None = None) -> list[str]:
        """Problems ki list; khali list = citation sahi hai."""
        problems = []
        if self.kind not in CITATION_KINDS:
            problems.append(f"kind galat hai: {self.kind!r}")
        if not (self.path or "").strip():
            problems.append("path khali hai")
        if not (self.command or "").strip():
            problems.append("command khali hai")
        if not isinstance(self.exit_code, int) or isinstance(
                self.exit_code, bool):
            problems.append("exit_code int nahi hai")
        if not (self.session_id or "").strip():
            problems.append("session_id khali hai")
        elif session_id is not None and self.session_id != session_id:
            problems.append("citation dusre session ka hai")
        return problems

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data) -> Citation:
        if not isinstance(data, dict):
            raise TypeError(f"citation dict nahi hai: {type(data).__name__}")
        return cls(
            kind=str(data.get("kind", "")),
            path=str(data.get("path", "")),
            command=str(data.get("command", "")),
            exit_code=data.get("exit_code"),
            session_id=str(data.get("session_id", "")),
            ts=float(data.get("ts") or 0.0),
            detail=str(data.get("detail", "")),
        )


# ---------------------------------------------------------------------------
# Claim detection — filesystem / test / build daave
# ---------------------------------------------------------------------------

# (kind, regex) — Hinglish + English dono, kyunki Dot dono bolta hai.
_CLAIM_PATTERNS = (
    ("test", re.compile(
        r"\b(tests?\s+(pass|passed|fail|failed|green|red)|"
        r"\d+\s*(passed|failed|pass|fail)\b|pytest\s+(pass|green|ok)|"
        r"sab\s+test\s+pass|test\s+pass\s+ho)", re.IGNORECASE)),
    ("build", re.compile(
        r"\b(build\s+(pass|passed|success|succeeded|fail|failed|green|"
        r"ho\s+gaya|ban\s+gaya)|compile\s+(ho\s+gaya|pass|success)|"
        r"lint\s+(pass|clean|green))", re.IGNORECASE)),
    ("filesystem", re.compile(
        r"(\b(file|folder|directory|repo|project)\s+"
        r"(exists?|hai|mila|khali|empty|nahi\s+hai)\b|"
        r"\b(save|saved|create|created|banaya|ban\s+gaya|likh\s+diya|"
        r"ho\s+gaya)\b[^.]{0,60}\.(py|js|ts|tsx|json|md|toml|txt|ya?ml)\b|"
        r"\.(py|js|ts|tsx|json|md|toml|txt|ya?ml)\b[^.]{0,60}"
        r"\b(save|saved|create|created|exists?|hai|mila|ban\s+gaya|"
        r"ho\s+gaya)\b|"
        r"\bfolders?\s+(khali|empty)\b|\bkhali\s+(hai|hain|folder)\b)",
        re.IGNORECASE)),
)

_PATH_IN_CLAIM = re.compile(
    r"([\w./\\-]+\.(?:py|js|ts|tsx|json|md|toml|txt|ya?ml))\b")

# Plan / negation claim nahi hai ("banana padega", "abhi save nahi hua").
_NOT_A_CLAIM = re.compile(
    r"\b(banana\s+padega|banayega|karna\s+padega|abhi\s+nahi|"
    r"nahi\s+hua|nahi\s+kiya|plan\s+hai|agla\s+step|will\s+create|"
    r"not\s+yet|verify\s+nahi\s+hua)\b", re.IGNORECASE)

BLOCKED_NOTE = ("Ye claim verify nahi hua — is session ka citation "
                "(path + command + exit_code) nahi hai, isliye hata diya.")


def detect_claims(text: str) -> list[dict]:
    """Text me filesystem/test/build daave dhoondho (sentence-wise)."""
    claims = []
    for sentence in re.split(r"(?<=[.!?\n])\s+", text or ""):
        s = sentence.strip()
        if not s or _NOT_A_CLAIM.search(s):
            continue
        for kind, pattern in _CLAIM_PATTERNS:
            if pattern.search(s):
                m = _PATH_IN_CLAIM.search(s)
                claims.append({"kind": kind, "sentence": s,
                               "path": m.group(1) if m else ""})
                break
    return claims


def _path_matches(claim_path: str, citation_path: str) -> bool:
    if not claim_path:
        return True
    cp = claim_path.replace("\\", "/").lower()
    xp = (citation_path or "").replace("\\", "/").lower()
    return xp == cp or xp.endswith("/" + cp) or cp.endswith("/" + xp) \
        or os.path.basename(xp) == os.path.basename(cp)


class SessionGrounding:
    """Ek chat session ke citations + claim gate."""

    def __init__(self, session_id: str | None = None):
        self.session_id = session_id or uuid.uuid4().hex[:12]
        self.citations: list[Citation] = []

    def record(self, citation: Citation) -> Citation:
        problems = citation.validate(self.session_id)
        if problems:
            raise ValueError("citation galat hai: " + "; ".join(problems))
        self.citations.append(citation)
        return citation

    def cite(self, kind: str, path: str, command: str, exit_code: int,
             detail: str = "") -> Citation:
        return self.record(Citation(kind, path, command, exit_code,
                                    self.session_id, detail=detail))

    def run_and_cite(self, kind: str, path: str, argv: list[str],
                     cwd: str | Path | None = None,
                     timeout: float = 120) -> tuple[Citation, str, str]:
        """Command asal me chalao, citation banao. (citation, out, err)"""
        try:
            proc = subprocess.run(argv, cwd=str(cwd) if cwd else None,
                                  capture_output=True, text=True, check=False,
                                  timeout=timeout)
            citation = self.cite(kind, path, " ".join(argv),
                                 proc.returncode)
            return citation, proc.stdout, proc.stderr
        except (OSError, subprocess.TimeoutExpired) as exc:
            citation = self.cite(kind, path, " ".join(argv), -1,
                                 detail=f"{type(exc).__name__}: {exc}")
            return citation, "", str(exc)

    def check_claim(self, claim: dict) -> tuple[bool, str]:
        """(ok, wajah) — citation hai to ok, warna block ki wajah."""
        for citation in self.citations:
            if citation.validate(self.session_id):
                continue
            if citation.kind != claim["kind"]:
                continue
            if not _path_matches(claim.get("path", ""), citation.path):
                continue
            return True, (f"citation: {citation.command} "
                          f"(exit {citation.exit_code}) {citation.path}")
        return False, (f"{claim['kind']} claim ke liye is session ka "
                       f"citation nahi hai")

    def gate_reply(self, text: str) -> tuple[str, list[dict]]:
        """Bina citation wale daave block karo.

        Returns (safe_text, blocked) — blocked har entry:
        {kind, sentence, path, reason}. Cited daave as-is rehte hain.
        """
        blocked = []
        out = text or ""
        for claim in detect_claims(out):
            ok, reason = self.check_claim(claim)
            if not ok:
                blocked.append({**claim, "reason": reason})
                out = out.replace(claim["sentence"], BLOCKED_NOTE, 1)
        return out, blocked


# ---------------------------------------------------------------------------
# Repo survey (naye chat boot)
# ---------------------------------------------------------------------------

def _atomic_write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2, ensure_ascii=False)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


def _discover_commands(root: Path, configs: list[str]) -> dict:
    """Configs se test/build/lint commands — sirf jo asal me likhe hain."""
    commands: dict[str, str] = {}
    for rel in configs:
        path = root / rel
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        name = Path(rel).name
        if name == "package.json":
            try:
                scripts = json.loads(text).get("scripts") or {}
            except (ValueError, AttributeError):
                scripts = {}
            for key in ("test", "build", "lint"):
                if key in scripts and key not in commands:
                    commands[key] = f"npm run {key}  # {scripts[key]}"
        elif name in ("Makefile", "makefile"):
            for key in ("test", "build", "lint"):
                if key not in commands and re.search(
                        rf"^{key}\s*:", text, re.MULTILINE):
                    commands[key] = f"make {key}"
        elif name == "pyproject.toml" and "test" not in commands:
            if "[tool.pytest" in text or "pytest" in text:
                commands["test"] = "python -m pytest"
            if "[tool.ruff" in text and "lint" not in commands:
                commands["lint"] = "ruff check ."
        elif name in ("pytest.ini", "tox.ini") and "test" not in commands:
            commands["test"] = "python -m pytest"
        elif name == "Cargo.toml":
            commands.setdefault("test", "cargo test")
            commands.setdefault("build", "cargo build")
        elif name == "go.mod":
            commands.setdefault("test", "go test ./...")
            commands.setdefault("build", "go build ./...")
    return commands


def survey_repo(root: str | Path,
                grounding: SessionGrounding | None = None,
                write_map: bool = True) -> dict:
    """Repo survey -> repo_map dict (+ .dot/repo_map.json).

    Fail ho to ``error`` me exact stderr/OSError — listing kabhi
    "khali" bol ke invent nahi hoti: error ke saath listing None hai.
    """
    root = Path(root)
    grounding = grounding or SessionGrounding()
    repo_map: dict = {
        "root": str(root),
        "session_id": grounding.session_id,
        "surveyed_at": time.time(),
        "ok": False,
        "error": None,
        "root_listing": None,
        "key_configs": [],
        "commands": {},
        "git": None,
        "citations": [],
    }
    try:
        entries = sorted(os.listdir(root))
    except OSError as exc:
        repo_map["error"] = f"{type(exc).__name__}: {exc}"
        citation = grounding.cite("survey", str(root),
                                  f"os.listdir({root})", -1,
                                  detail=repo_map["error"])
        repo_map["citations"].append(citation.to_dict())
        if write_map and root.is_dir():
            _atomic_write_json(root / ".dot" / "repo_map.json", repo_map)
        return repo_map

    repo_map["root_listing"] = entries
    citation = grounding.cite(
        "survey", str(root), f"os.listdir({root})", 0,
        detail=f"{len(entries)} entries")
    repo_map["citations"].append(citation.to_dict())

    configs = []
    for sub in _CONFIG_SUBDIRS:
        for name in KEY_CONFIGS:
            rel = f"{sub}/{name}" if sub else name
            if (root / rel).exists() and rel not in configs:
                configs.append(rel)
    repo_map["key_configs"] = configs
    repo_map["commands"] = _discover_commands(root, configs)

    # git status — asal command, exact stderr fail par.
    git_citation, out, err = grounding.run_and_cite(
        "git", str(root), ["git", "-C", str(root), "status",
                           "--porcelain", "--branch"], timeout=30)
    repo_map["citations"].append(git_citation.to_dict())
    if git_citation.exit_code == 0:
        lines = out.splitlines()
        repo_map["git"] = {
            "branch_line": lines[0] if lines else "",
            "dirty_files": [ln[3:] for ln in lines[1:] if len(ln) > 3],
            "dirty_count": max(0, len(lines) - 1),
        }
    else:
        repo_map["git"] = {"error": err.strip() or git_citation.detail,
                           "exit_code": git_citation.exit_code}

    repo_map["ok"] = True
    if write_map:
        _atomic_write_json(root / ".dot" / "repo_map.json", repo_map)
    return repo_map


def render_repo_report(repo_map: dict) -> str:
    """Survey report — sirf cited sach; fail par exact stderr."""
    if not repo_map.get("ok"):
        return ("Repo survey fail hua. Exact error:\n"
                f"{repo_map.get('error')}\n"
                "Isse aage kuch claim nahi kar sakta — pehle ye "
                "error theek karo.")
    lines = [f"Repo: {repo_map['root']}",
             f"Root entries ({len(repo_map['root_listing'])}): "
             + ", ".join(repo_map["root_listing"][:40])]
    if repo_map["key_configs"]:
        lines.append("Key configs: " + ", ".join(repo_map["key_configs"]))
    else:
        lines.append("Key configs: koi known config nahi mila "
                     "(survey me check hua).")
    if repo_map["commands"]:
        lines.append("Commands mile: " + "; ".join(
            f"{k} = {v}" for k, v in sorted(repo_map["commands"].items())))
    else:
        lines.append("Commands: test/build/lint koi config se nahi mila.")
    git = repo_map.get("git") or {}
    if "error" in git:
        lines.append(f"Git status fail (exit {git['exit_code']}): "
                     f"{git['error']}")
    elif git:
        lines.append(f"Git: {git['branch_line']} | "
                     f"dirty files: {git['dirty_count']}")
    return "\n".join(lines)
