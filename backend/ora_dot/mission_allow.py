"""Mission acceptance specs: what a model-written spec may run or touch.

Scan F-15 / F-16. The mission planner is a model, so its
``acceptance_specs`` are untrusted data. Before this module a spec only
had to be "a non-empty list of strings" and was then run with
``subprocess.run`` — no allow-list, no approval, no guard — so a
prompt-injected plan could start any program. File checks also joined a
model-chosen path onto the project root without checking it stayed
inside.

Rules (data, not code — extend ``_NPM_SCRIPTS`` etc. deliberately):
- argv list only; program is a known developer tool, never an
  interpreter running inline code (``-c``, ``-e``, ``-Command``, ``/c``);
- a program is a bare name, or exactly ``sys.executable``;
- no shell metacharacters, no path that leaves the project root;
- file checks stay inside the project root (symlinks resolved).

A spec that fails is rejected with a plain message. There is no
approval card here on purpose: verification runs unattended, so
"rejected, ask the user to run it themselves" is the only safe answer.
"""

import re
import sys
from pathlib import Path

MAX_ARGS = 64
MAX_ARG_LEN = 1000

COMMAND_KEYS = ("build", "lint", "tests", "forward", "rollback",
                "formatter", "diff")
FILE_KINDS = ("file", "config", "test_file")

_META = set("&|;<>^%$`\n\r\x00")
_PY_NAME = re.compile(r"^python(\d+(\.\d+)*)?$")
_DRIVE = re.compile(r"^[A-Za-z]:([\\/]|$)")

_PY_MODULES = {"pytest", "ruff", "mypy", "build", "black", "flake8"}
_NPM_SCRIPTS = {"build", "test", "lint", "format", "format:check",
                "typecheck", "type-check", "check", "test:unit"}
_NPX_TOOLS = {"tsc", "vitest", "eslint", "prettier", "jest"}
_MAKE_TARGETS = {"build", "test", "lint", "check", "format"}
_GIT_SUBCOMMANDS = {"diff", "status", "log", "show"}
_GIT_BAD_PREFIXES = ("-c", "-C", "--exec", "--output", "-o",
                     "--ext-diff", "--git-dir", "--work-tree",
                     "--upload", "--receive")
_PYTEST_BAD = {"-p", "-c"}


def _prog(arg0: str) -> str | None:
    """Normalised program name, or None if arg0 is not allowed as a
    program (a path other than sys.executable is never allowed: a
    planted binary with a friendly name must not pass)."""
    if "/" in arg0 or "\\" in arg0:
        try:
            if Path(arg0).resolve() != Path(sys.executable).resolve():
                return None
        except OSError:
            return None
        name = Path(arg0).name
    else:
        name = arg0
    name = name.lower()
    for ext in (".exe", ".cmd"):
        name = name.removesuffix(ext)
    if name in ("py", "python3") or _PY_NAME.match(name):
        return "python"
    return name


def _path_like_error(arg: str) -> str | None:
    value = arg.split("=", 1)[1] if arg.startswith("--") and "=" in arg \
        else arg
    if value.startswith(("/", "\\")) or _DRIVE.match(value):
        return f"absolute path not allowed: {arg[:60]!r}"
    if ".." in re.split(r"[\\/]", value.split("::", 1)[0]):
        return f"path leaves project root: {arg[:60]!r}"
    return None


def argv_error(argv) -> str | None:
    """None when ``argv`` is an allowed developer command, else a plain
    reason string (no traceback, no echo of long values)."""
    if not isinstance(argv, (list, tuple)) or not argv:
        return "command must be a non-empty argv list of strings"
    if len(argv) > MAX_ARGS:
        return f"too many arguments (max {MAX_ARGS})"
    for arg in argv:
        if not isinstance(arg, str) or not arg:
            return "every argument must be a non-empty string"
        if len(arg) > MAX_ARG_LEN:
            return f"argument too long (max {MAX_ARG_LEN} chars)"
        if _META & set(arg):
            return "shell metacharacters are not allowed in arguments"
    prog = _prog(argv[0])
    if prog is None:
        return "program path is not allowed (use a bare tool name)"
    for arg in argv[1:]:
        err = _path_like_error(arg)
        if err:
            return err
    rest = list(argv[1:])
    if prog == "python":
        if len(rest) < 2 or rest[0] != "-m" or rest[1] not in _PY_MODULES:
            return ("python is allowed only as `python -m "
                    f"{{{', '.join(sorted(_PY_MODULES))}}}`")
        return _pytest_error(rest[2:]) if rest[1] == "pytest" else None
    if prog == "pytest":
        return _pytest_error(rest)
    if prog == "ruff":
        if not rest or rest[0] not in ("check", "format"):
            return "ruff is allowed only as `ruff check|format`"
        return None
    if prog == "npm":
        if rest == ["test"]:
            return None
        if len(rest) == 2 and rest[0] == "run" and rest[1] in _NPM_SCRIPTS:
            return None
        return ("npm is allowed only as `npm test` or `npm run "
                f"{{{', '.join(sorted(_NPM_SCRIPTS))}}}`")
    if prog == "npx":
        if len(rest) >= 2 and rest[0] in ("--no-install", "--no") \
                and rest[1] in _NPX_TOOLS:
            return None
        return ("npx is allowed only as `npx --no-install "
                f"{{{', '.join(sorted(_NPX_TOOLS))}}}` (no downloads)")
    if prog == "make":
        if len(rest) == 1 and rest[0] in _MAKE_TARGETS:
            return None
        return ("make is allowed only for "
                f"{{{', '.join(sorted(_MAKE_TARGETS))}}}")
    if prog == "git":
        if not rest or rest[0] not in _GIT_SUBCOMMANDS:
            return ("git is allowed only for read commands "
                    f"{{{', '.join(sorted(_GIT_SUBCOMMANDS))}}}")
        if any(a.startswith(_GIT_BAD_PREFIXES) for a in rest[1:]):
            return "git option not allowed (config/exec/output)"
        return None
    return f"program not in the allow-list: {argv[0][:40]!r}"


def _pytest_error(args) -> str | None:
    if any(a in _PYTEST_BAD for a in args):
        return "pytest -p / -c are not allowed (they load code/config)"
    return None


def path_error(rel, root=None) -> str | None:
    """None when ``rel`` is a relative path that stays inside the
    project root (lexically; with ``root`` also after symlinks)."""
    if not isinstance(rel, str) or not rel.strip():
        return "path is empty"
    if "\x00" in rel:
        return "path has a NUL byte"
    if rel.startswith(("/", "\\")) or _DRIVE.match(rel):
        return f"path is outside the project root: {rel[:60]!r}"
    if ".." in re.split(r"[\\/]", rel):
        return f"path is outside the project root: {rel[:60]!r}"
    if root is not None:
        base = Path(root).resolve()
        try:
            target = (base / rel).resolve()
        except (OSError, RuntimeError, ValueError):
            return f"path cannot be resolved: {rel[:60]!r}"
        if target != base and base not in target.parents:
            return f"path is outside the project root: {rel[:60]!r}"
    return None


def spec_error(spec, root=None) -> str | None:
    """First problem with one acceptance spec, or None."""
    if not isinstance(spec, dict):
        return "spec is not an object"
    kind = str(spec.get("kind") or "")
    if kind in FILE_KINDS:
        err = path_error(spec.get("path"), root)
        if err:
            return err
    for key in COMMAND_KEYS:
        if spec.get(key) is None:
            continue
        err = argv_error(spec[key])
        if err:
            return f"{key}: {err} (allow-list: mission_allow)"
    return None


def specs_errors(specs, root=None) -> list[tuple[str, str]]:
    """[(spec id, reason)] for every spec that is not allowed."""
    bad = []
    for spec in list(specs or []):
        err = spec_error(spec, root)
        if err:
            ident = str(spec.get("id") or spec.get("path") or "check") \
                if isinstance(spec, dict) else "check"
            bad.append((ident, err))
    return bad
