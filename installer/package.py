"""Assemble the ORA dot Windows install payload.

Copies the app (backend, built frontend, requirements, launcher) into
installer/staging/ora-dot/ and writes a manifest.json with a SHA-256 for
every file. The NSIS installer ships exactly this tree — nothing else.

Fails loudly when the built frontend is missing: shipping an installer
without the UI would install a backend-only app and nobody would notice
until first run.

Usage:
    python3 installer/package.py [--staging DIR] [--clean]

Run from the repo root (or anywhere — paths are resolved from this file).
"""

import hashlib
import json
import re
import shutil
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
INSTALLER_DIR = Path(__file__).resolve().parent
DEFAULT_STAGING = INSTALLER_DIR / "staging" / "ora-dot"

# What goes into the installer, relative to the repo root.
PAYLOAD = [
    ("backend", "backend"),
    # Desktop shell (v2 lane D): the Windows tray companion
    # (dot_companion.py) + the Ask Dot handler (ask_dot.py). Both are
    # standard-library only — no new dependencies.
    ("desktop", "desktop"),
    ("frontend/dist", "frontend/dist"),
    ("requirements.txt", "requirements.txt"),
    ("README.md", "README.md"),
]

# Launcher scripts live in installer/ and are copied to the payload root.
# watchdog.ps1 ships too: the NSIS installer registers it as the
# "ORA Dot Watchdog" scheduled task pointing at $INSTDIR\watchdog.ps1.
LAUNCHERS = ["launch-ora-dot.bat", "watchdog.ps1"]

# Never ship these, even if they sit inside a copied tree.
EXCLUDE_DIRS = {"__pycache__", ".venv", "node_modules", ".git"}
EXCLUDE_FILES = {".DS_Store", "Thumbs.db"}
# Never ship user data or local state.
EXCLUDE_PATHS = {"data", "installer/staging", "installer/ORADotSetup.exe"}


def app_version() -> str:
    """The app version, from backend/ora_dot/__init__.py — one source."""
    text = (REPO_ROOT / "backend" / "ora_dot" / "__init__.py").read_text(
        encoding="utf-8"
    )
    m = re.search(r'__version__\s*=\s*"([^"]+)"', text)
    if not m:
        raise SystemExit("package.py: no __version__ in backend/ora_dot/__init__.py")
    return m.group(1)


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _copy_tree(src: Path, dst: Path, files: list[Path]) -> None:
    for item in sorted(src.rglob("*")):
        rel = item.relative_to(src)
        if any(part in EXCLUDE_DIRS for part in rel.parts):
            continue
        if item.name in EXCLUDE_FILES:
            continue
        if item.is_dir():
            continue
        target = dst / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(item, target)
        files.append(target)


def package(staging: Path = DEFAULT_STAGING) -> dict:
    """Assemble the payload. Returns the manifest dict."""
    # The built frontend must exist — without it the installed app has
    # no UI, and the backend would only serve its placeholder page.
    dist = REPO_ROOT / "frontend" / "dist"
    if not (dist / "index.html").is_file():
        raise SystemExit(
            "package.py: frontend/dist/index.html is missing — "
            "run 'npm run build' in frontend/ first"
        )
    if not list(dist.rglob("*")):
        raise SystemExit("package.py: frontend/dist is empty")

    if staging.exists():
        shutil.rmtree(staging)
    staging.mkdir(parents=True)

    files: list[Path] = []
    for src_rel, dst_rel in PAYLOAD:
        src = REPO_ROOT / src_rel
        dst = staging / dst_rel
        if src.is_dir():
            _copy_tree(src, dst, files)
        else:
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, dst)
            files.append(dst)
    for name in LAUNCHERS:
        src = INSTALLER_DIR / name
        if not src.is_file():
            raise SystemExit(f"package.py: missing launcher {src}")
        shutil.copyfile(src, staging / name)
        files.append(staging / name)

    version = app_version()
    manifest = {
        "name": "ORA dot",
        "version": version,
        "files": [
            {
                "path": f.relative_to(staging).as_posix(),
                "sha256": _sha256(f),
                "bytes": f.stat().st_size,
            }
            for f in sorted(files)
        ],
    }
    manifest["total_bytes"] = sum(f["bytes"] for f in manifest["files"])
    (staging / "manifest.json").write_text(
        json.dumps(manifest, indent=2), encoding="utf-8"
    )
    return manifest


def main(argv: list[str]) -> int:
    staging = DEFAULT_STAGING
    if "--staging" in argv:
        staging = Path(argv[argv.index("--staging") + 1])
    manifest = package(staging)
    print(
        f"ORA dot {manifest['version']}: "
        f"{len(manifest['files'])} files, "
        f"{manifest['total_bytes'] / 1024:.0f} KB -> {staging}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
