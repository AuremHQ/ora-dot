#!/usr/bin/env python3
"""Enforce standards.config mechanically. Exit 1 on any violation.

Machine-checked here: required files, the 5 agent roles, CI shape (required
jobs, no soft steps), OWASP secret scan on non-test source, HTML a11y basics
(page lang, img alt) and absence of override markers. SOLID and the deeper
OWASP/a11y review are enforced by the arch/qa agent roles, not by this script.
"""
from __future__ import annotations

import re
import sys
import tomllib
from pathlib import Path

import yaml

SECRET_PATTERNS = [
    re.compile(r"AKIA[0-9A-Z]{16}"),
    re.compile(r"sk_live_[A-Za-z0-9]{10,}"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"gh[pousr]_[A-Za-z0-9]{30,}"),
]
OVERRIDE_MARKERS = ["[regression-approved]", "[bloat-approved]", "[coverage-approved]",
                    "# static-grep-ok", "[docs-only]", "[no-test-needed]"]
SKIP_DIRS = {".git", "node_modules", ".venv", "__pycache__", ".ci-baselines", ".tools"}
CODE_EXT = {".py", ".js", ".sh", ".yml", ".yaml", ".toml"}
MAX_BYTES = 1_000_000


def _files(root: Path):
    for p in root.rglob("*"):
        if not p.is_file() or SKIP_DIRS & set(p.relative_to(root).parts):
            continue
        yield p


def _read(p: Path) -> str | None:
    try:
        if p.stat().st_size > MAX_BYTES:
            return None
        return p.read_text(encoding="utf-8")
    except (UnicodeDecodeError, OSError):
        return None


def _walk_soft(node, path="") -> list[str]:
    hits = []
    if isinstance(node, dict):
        for k, v in node.items():
            if k == "continue-on-error" and v not in (False, "false"):
                hits.append(path or "?")
            if k == "run" and isinstance(v, str) and re.search(r"\|\|\s*(true|:)\s*$", v, re.MULTILINE):
                hits.append(f"{path} (|| true)")
            hits += _walk_soft(v, f"{path}/{k}")
    elif isinstance(node, list):
        for i, v in enumerate(node):
            hits += _walk_soft(v, f"{path}[{i}]")
    return hits


_TICK = re.compile(r"`([^`\n]+)`")


def _looks_like_path(tok: str) -> bool:
    if re.search(r"[\s*<>=:(){}$|;&]", tok) or tok.startswith(("http", "-", "$", "/")):
        return False
    return "/" in tok or bool(re.search(r"\.(md|json|py|yml|yaml|sh|toml|config|txt|jsx?|html)$", tok))


def _check_index_links(root: Path, files: list[str]) -> list[str]:
    out: list[str] = []
    base = root.resolve()
    for rel in files:
        f = root / rel
        if not f.is_file():
            out.append(f"index file missing: {rel}")
            continue
        for tok in sorted(set(_TICK.findall(f.read_text(encoding="utf-8")))):
            if not _looks_like_path(tok):
                continue
            target = (root / tok).resolve()
            if base not in (target, *target.parents):
                out.append(f"{rel}: link {tok} points outside the repo")
            elif not target.exists():
                out.append(f"{rel}: dead link {tok}")
    return out


def run(root: Path) -> list[str]:
    root = Path(root)
    cfg = tomllib.loads((root / "standards.config").read_text())
    out: list[str] = []

    for rel in cfg.get("required_files", {}).get("paths", []):
        if not (root / rel).is_file():
            out.append(f"missing required file: {rel}")

    ag = cfg.get("agents", {})
    for role in ag.get("roles", []):
        f = root / ag.get("dir", ".claude/agents") / f"{role}.md"
        if not f.is_file():
            out.append(f"missing agent role: {role}")
            continue
        text = f.read_text()
        m = re.match(r"^---\n(.*?)\n---\n", text, re.DOTALL)
        if not m or not re.search(rf"^name:\s*{re.escape(role)}\s*$", m.group(1), re.MULTILINE):
            out.append(f"agent role {role}: frontmatter must contain 'name: {role}'")

    ci = cfg.get("ci", {})
    pattern = ci.get("workflows_glob") or ci.get("workflow", ".github/workflows/ci.yml")
    wfs = sorted(p for p in root.glob(pattern) if p.is_file())
    if not wfs:
        out.append(f"missing CI workflow: {pattern}")
    else:
        jobs: dict = {}
        soft: list[str] = []
        for wf in wfs:
            doc = yaml.safe_load(wf.read_text()) or {}
            jobs.update(doc.get("jobs") or {})
            soft += [f"{wf.name}:{h}" for h in _walk_soft(doc)]
        for j in ci.get("required_jobs", []):
            if j not in jobs:
                out.append(f"CI missing required job: {j}")
        budget = int(ci.get("max_soft_steps", 0))
        if len(soft) > budget:
            out.append(f"CI soft steps (continue-on-error/|| true): {len(soft)} > budget {budget}: "
                       + "; ".join(soft))

    excl = cfg.get("owasp", {}).get("secret_scan_exclude", [])
    ov_excl = cfg.get("overrides", {}).get("exclude", [])
    excl_all = [*excl, "tools/ci/", "scripts/scaffold/"]
    for p in _files(root):
        rel = p.relative_to(root).as_posix()
        text = _read(p)
        if text is None:
            continue
        if not any(e in rel for e in excl_all):
            for pat in SECRET_PATTERNS:
                if pat.search(text):
                    out.append(f"possible secret in {rel} (pattern {pat.pattern[:18]}...)")
                    break
        if p.suffix in CODE_EXT and not any(e in rel for e in [*excl_all, *ov_excl]):
            for mk in OVERRIDE_MARKERS:
                if mk in text:
                    out.append(f"override marker {mk} in {rel} (needs reviewer, never self-added)")

    for g in cfg.get("accessibility", {}).get("html_globs", []):
        for p in root.glob(g):
            if SKIP_DIRS & set(p.relative_to(root).parts) or not p.is_file():
                continue
            text = _read(p)
            if text is None:
                continue
            text = re.sub(r"<!--.*?-->", "", text, flags=re.DOTALL)
            rel = p.relative_to(root).as_posix()
            if re.search(r"<html\b", text, re.IGNORECASE) and not re.search(r"<html[^>]*\blang=", text, re.IGNORECASE):
                out.append(f"a11y: {rel} <html> has no lang")
            for tag in re.findall(r"<img\b[^>]*>", text, re.IGNORECASE):
                if not re.search(r"\balt=", tag, re.IGNORECASE):
                    out.append(f"a11y: {rel} <img> without alt")
                    break
    out += _check_index_links(root, cfg.get("index_links", {}).get("files", []))
    return out


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    root = Path(argv[0]) if argv else Path(__file__).resolve().parents[2]
    try:
        v = run(root)
    except FileNotFoundError as exc:
        print(f"FAIL cannot read standards.config: {exc}")
        return 1
    for line in v:
        print("FAIL", line)
    print(f"standards: {len(v)} violation(s)")
    return 1 if v else 0


if __name__ == "__main__":
    raise SystemExit(main())
