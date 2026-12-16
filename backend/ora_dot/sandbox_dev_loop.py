"""F0.5 (P10): the sandbox dev loop — precondition for the skill forge.

Self-Ability Plan v3: when Dot is missing an ability it will forge a
skill itself (F1+). Before any forge starts, this loop must be solid:

    write files -> run tests -> capture output -> fix -> re-run

inside an isolated folder, inside a hard budget, without ever touching
the main codebase and without a human hand in the cycle.

Locked forge budget (per forge): max 25 model calls, 15 minutes wall
clock, 500 MB disk. A caller may lower the caps (tests do); nobody may
raise them above the locked values.

Safety properties enforced here, not by the caller:
- Writes land only inside a fresh sandbox folder. Absolute paths,
  ``..`` traversal and symlinked components are rejected — for the
  initial files and for every fixer rewrite alike.
- The test command is an argv list, never a shell string.
- Each run gets only the time left in the budget; on timeout (or disk
  overflow) the whole process tree is killed, grandchildren included.
- Child processes get a scrubbed environment: no secret-looking
  variables, HOME/TEMP inside the sandbox, PYTHONPATH = sandbox only.
- Captured output is head+tail bounded and secret-masked before it is
  stored or handed to the fixer (the model-call stand-in).
- One fixer invocation = one model call, counted before it runs, so
  the cap holds even if the fixer raises.
"""

from __future__ import annotations

import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Mapping, Optional, Sequence, Union

LOCKED_MAX_MODEL_CALLS = 25
LOCKED_MAX_SECONDS = 15 * 60
LOCKED_MAX_DISK_BYTES = 500 * 1024 * 1024

_OUTPUT_HEAD = 4000
_OUTPUT_TAIL = 4000
_MASK_MARGIN = 1024  # extra bytes read past each cut so masking sees context
_FINAL_FILE_MAX = 1024 * 1024
_LOOP_DIR = ".loop"  # reserved inside the sandbox for runner output

_SECRET_NAME_RE = re.compile(
    r"(KEY|TOKEN|SECRET|PASSWORD|PASSWD|AUTH|CREDENTIAL|PRIVATE|SESSION|COOKIE)",
    re.IGNORECASE,
)
_SECRET_PATTERNS = [
    re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._\-+/=]{8,}"),
    re.compile(
        r"(?i)\b(api[_-]?key|access[_-]?token|auth|password|passwd|secret|token)"
        r"(\s*[:=]\s*)['\"]?[^\s'\"]+"
    ),
    re.compile(r"\bsk-[A-Za-z0-9_\-]{10,}"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{10,}"),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{10,}"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\bxox[baprs]-[A-Za-z0-9\-]{10,}"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----",
               re.DOTALL),
]

FileContent = Union[str, bytes]
# The fixer is the model call: it receives the run history (masked,
# bounded output) and returns files to write for the next attempt.
Fixer = Callable[[list["RunRecord"]], Mapping[str, FileContent]]


def mask_secrets(text: str, extra_values: Sequence[str] = ()) -> str:
    """Replace secret-looking values with [REDACTED]. Exact known values
    (e.g. secret env vars of this process) are masked first."""
    for value in sorted({v for v in extra_values if v and len(v) >= 6},
                        key=len, reverse=True):
        text = text.replace(value, "[REDACTED]")
    for pattern in _SECRET_PATTERNS:
        text = pattern.sub(
            lambda m: (m.group(1) + m.group(2) + "[REDACTED]")
            if m.lastindex and m.lastindex >= 2 else "[REDACTED]",
            text,
        )
    return text


@dataclass(frozen=True)
class ForgeBudget:
    """Per-forge caps. Defaults are the locked budget; lower is allowed
    (tests, cautious runs), higher is refused."""

    max_model_calls: int = LOCKED_MAX_MODEL_CALLS
    max_seconds: float = LOCKED_MAX_SECONDS
    max_disk_bytes: int = LOCKED_MAX_DISK_BYTES

    def __post_init__(self) -> None:
        if not 1 <= self.max_model_calls <= LOCKED_MAX_MODEL_CALLS:
            raise ValueError(
                f"max_model_calls must be 1..{LOCKED_MAX_MODEL_CALLS}")
        if not 0 < self.max_seconds <= LOCKED_MAX_SECONDS:
            raise ValueError(f"max_seconds must be 0..{LOCKED_MAX_SECONDS}")
        if not 0 < self.max_disk_bytes <= LOCKED_MAX_DISK_BYTES:
            raise ValueError(
                f"max_disk_bytes must be 0..{LOCKED_MAX_DISK_BYTES}")


@dataclass
class RunRecord:
    attempt: int
    exit_code: Optional[int]
    stdout: str
    stderr: str
    timed_out: bool = False
    disk_exceeded: bool = False
    duration_seconds: float = 0.0


@dataclass
class LoopResult:
    status: str  # passed | failed | budget_exhausted | timeout |
    #              disk_exceeded | error
    attempts: int
    model_calls: int
    elapsed_seconds: float
    history: list[RunRecord] = field(default_factory=list)
    final_files: dict[str, str] = field(default_factory=dict)
    sandbox_path: str = ""
    reason: str = ""


class SandboxDevLoop:
    def __init__(self, root: Union[str, Path],
                 budget: Optional[ForgeBudget] = None) -> None:
        self.root = Path(root)
        self.budget = budget or ForgeBudget()
        # Exact secret values of this process, masked out of any output
        # even if a child somehow prints them.
        self._secret_values = [v for k, v in os.environ.items()
                               if _SECRET_NAME_RE.search(k)]

    # ------------------------------------------------------------ public

    def run(self, files: Mapping[str, FileContent],
            fixer: Optional[Fixer] = None,
            command: Optional[Sequence[str]] = None,
            keep_sandbox: bool = False) -> LoopResult:
        cmd = self._validate_command(command)
        if not files:
            raise ValueError("files must not be empty")
        self.root.mkdir(parents=True, exist_ok=True)
        sandbox = Path(tempfile.mkdtemp(prefix="forge-", dir=self.root))
        started = time.monotonic()
        deadline = started + self.budget.max_seconds
        history: list[RunRecord] = []
        written: set[str] = set()
        model_calls = 0
        status, reason = "failed", ""
        try:
            # Initial write: a bad path / oversized payload is the
            # caller's bug, so it raises instead of becoming a status.
            self._write_files(sandbox, files, written)
            while True:
                record = self._run_once(sandbox, cmd, deadline,
                                        attempt=len(history) + 1)
                history.append(record)
                if record.disk_exceeded:
                    status, reason = "disk_exceeded", "disk cap exceeded"
                    break
                if record.timed_out:
                    status, reason = "timeout", "time budget exhausted"
                    break
                if record.exit_code == 0:
                    status = "passed"
                    break
                if fixer is None:
                    status = "failed"
                    break
                if model_calls >= self.budget.max_model_calls:
                    status = "budget_exhausted"
                    reason = f"model call cap ({self.budget.max_model_calls})"
                    break
                if time.monotonic() >= deadline:
                    status, reason = "budget_exhausted", "time cap"
                    break
                model_calls += 1  # count before the call: cap holds on raise
                try:
                    fix = fixer(list(history))
                except Exception as exc:  # fixer/model failure, not a crash
                    status = "error"
                    reason = mask_secrets(f"fixer raised: {exc!r}",
                                          self._secret_values)
                    break
                if not fix:
                    status, reason = "error", "fixer returned no files"
                    break
                try:
                    self._write_files(sandbox, fix, written)
                except ValueError as exc:
                    # A fixer trying to write outside the sandbox is a
                    # contained error, never a write that lands.
                    status, reason = "error", str(exc)
                    break
                if self._disk_usage(sandbox) > self.budget.max_disk_bytes:
                    status, reason = "disk_exceeded", "disk cap exceeded"
                    break
            return LoopResult(
                status=status,
                attempts=len(history),
                model_calls=model_calls,
                elapsed_seconds=time.monotonic() - started,
                history=history,
                final_files=self._read_final(sandbox, written),
                sandbox_path=str(sandbox),
                reason=reason,
            )
        finally:
            if not keep_sandbox:
                shutil.rmtree(sandbox, ignore_errors=True)

    # ------------------------------------------------------------ writes

    def _write_files(self, sandbox: Path,
                     files: Mapping[str, FileContent],
                     written: set[str]) -> None:
        prepared: list[tuple[Path, bytes, str]] = []
        total = 0
        for rel, content in files.items():
            target = self._safe_target(sandbox, rel)
            data = content.encode() if isinstance(content, str) else bytes(content)
            total += len(data)
            prepared.append((target, data, rel))
        if total > self.budget.max_disk_bytes:
            raise ValueError(
                f"files total {total} bytes, over the "
                f"{self.budget.max_disk_bytes}-byte disk cap")
        for target, data, rel in prepared:
            target.parent.mkdir(parents=True, exist_ok=True)
            # Re-check after mkdir: no component may be a symlink that
            # redirects the write out of the sandbox.
            self._assert_no_symlink_escape(sandbox, target)
            target.write_bytes(data)
            written.add(rel)

    def _safe_target(self, sandbox: Path, rel: str) -> Path:
        if not rel or Path(rel).is_absolute() or re.match(r"^[A-Za-z]:", rel):
            raise ValueError(f"path must be relative to the sandbox: {rel!r}")
        parts = Path(rel).parts
        if any(part in ("..", "") for part in parts):
            raise ValueError(f"path escapes the sandbox: {rel!r}")
        if parts[0] == _LOOP_DIR:
            raise ValueError(f"{_LOOP_DIR}/ is reserved for the runner")
        target = sandbox.joinpath(*parts)
        self._assert_no_symlink_escape(sandbox, target)
        return target

    @staticmethod
    def _assert_no_symlink_escape(sandbox: Path, target: Path) -> None:
        current = sandbox
        for part in target.relative_to(sandbox).parts:
            current = current / part
            if current.is_symlink():
                raise ValueError(f"symlink in sandbox path: {current.name}")

    @staticmethod
    def _disk_usage(sandbox: Path) -> int:
        total = 0
        for dirpath, dirnames, filenames in os.walk(sandbox):
            dirnames[:] = [d for d in dirnames
                           if not os.path.islink(os.path.join(dirpath, d))]
            for name in filenames:
                try:
                    total += os.lstat(os.path.join(dirpath, name)).st_size
                except OSError:
                    pass
        return total

    def _read_final(self, sandbox: Path, written: set[str]) -> dict[str, str]:
        final: dict[str, str] = {}
        for rel in sorted(written):
            path = sandbox.joinpath(*Path(rel).parts)
            try:
                if path.is_symlink() or not path.is_file():
                    continue
                if path.stat().st_size > _FINAL_FILE_MAX:
                    continue
                final[rel] = mask_secrets(
                    path.read_bytes().decode("utf-8", "replace"),
                    self._secret_values)
            except OSError:
                continue
        return final

    # -------------------------------------------------------------- runs

    @staticmethod
    def _validate_command(command: Optional[Sequence[str]]) -> list[str]:
        if command is None:
            return [sys.executable, "-m", "pytest", "-q",
                    "-p", "no:cacheprovider"]
        if isinstance(command, (str, bytes)) or not command:
            raise ValueError("command must be a non-empty argv list, "
                             "never a shell string")
        if not all(isinstance(part, str) and part for part in command):
            raise ValueError("command parts must be non-empty strings")
        return list(command)

    def _child_env(self, sandbox: Path) -> dict[str, str]:
        keep = ("PATH", "LANG", "LC_ALL", "SystemRoot", "WINDIR", "COMSPEC",
                "PATHEXT", "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE")
        env = {k: os.environ[k] for k in keep
               if k in os.environ and not _SECRET_NAME_RE.search(k)}
        tmp = sandbox / _LOOP_DIR / "tmp"
        tmp.mkdir(parents=True, exist_ok=True)
        env.update({
            "HOME": str(sandbox),
            "TMPDIR": str(tmp), "TMP": str(tmp), "TEMP": str(tmp),
            "PYTHONPATH": str(sandbox),
            "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONNOUSERSITE": "1",
            "ORA_DOT_SANDBOX": "1",
        })
        return env

    def _run_once(self, sandbox: Path, cmd: list[str], deadline: float,
                  attempt: int) -> RunRecord:
        loop_dir = sandbox / _LOOP_DIR
        loop_dir.mkdir(parents=True, exist_ok=True)
        out_path = loop_dir / f"stdout-{attempt}.log"
        err_path = loop_dir / f"stderr-{attempt}.log"
        started = time.monotonic()
        timed_out = disk_exceeded = False
        popen_kw: dict = {}
        if os.name == "nt":
            popen_kw["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
        else:
            popen_kw["start_new_session"] = True
        with open(out_path, "wb") as out_f, open(err_path, "wb") as err_f:
            proc = subprocess.Popen(
                cmd, cwd=sandbox, env=self._child_env(sandbox),
                stdin=subprocess.DEVNULL, stdout=out_f, stderr=err_f,
                **popen_kw)
            last_disk_check = 0.0
            while proc.poll() is None:
                now = time.monotonic()
                if now >= deadline:
                    timed_out = True
                    self._kill_tree(proc)
                    break
                if now - last_disk_check >= 0.1:
                    last_disk_check = now
                    if self._disk_usage(sandbox) > self.budget.max_disk_bytes:
                        disk_exceeded = True
                        self._kill_tree(proc)
                        break
                time.sleep(0.02)
            exit_code = proc.wait()
        if not disk_exceeded and \
                self._disk_usage(sandbox) > self.budget.max_disk_bytes:
            disk_exceeded = True  # finished fast, but over the cap
        return RunRecord(
            attempt=attempt,
            exit_code=exit_code,
            stdout=self._capture(out_path),
            stderr=self._capture(err_path),
            timed_out=timed_out,
            disk_exceeded=disk_exceeded,
            duration_seconds=time.monotonic() - started,
        )

    @staticmethod
    def _kill_tree(proc: subprocess.Popen) -> None:
        """Kill the whole process tree, grandchildren included."""
        if proc.poll() is not None:
            return
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                timeout=10, check=False)
            if proc.poll() is None:
                proc.kill()
        else:
            try:
                os.killpg(proc.pid, signal.SIGTERM)
            except (ProcessLookupError, PermissionError):
                proc.terminate()
            try:
                proc.wait(timeout=1)
                return
            except subprocess.TimeoutExpired:
                pass
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                proc.kill()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()

    def _capture(self, path: Path) -> str:
        """Head+tail of a captured stream, secret-masked, bounded."""
        try:
            size = path.stat().st_size
            with open(path, "rb") as fh:
                if size <= _OUTPUT_HEAD + _OUTPUT_TAIL:
                    raw = fh.read()
                    return mask_secrets(raw.decode("utf-8", "replace"),
                                        self._secret_values)
                head = fh.read(_OUTPUT_HEAD + _MASK_MARGIN)
                fh.seek(size - (_OUTPUT_TAIL + _MASK_MARGIN))
                tail = fh.read()
        except OSError:
            return ""
        head_text = mask_secrets(head.decode("utf-8", "replace"),
                                 self._secret_values)[:_OUTPUT_HEAD]
        tail_text = mask_secrets(tail.decode("utf-8", "replace"),
                                 self._secret_values)[-_OUTPUT_TAIL:]
        return (f"{head_text}\n... [truncated: {size} bytes total, "
                f"head+tail shown] ...\n{tail_text}")


def _dummy_acceptance() -> int:
    """F0.5 acceptance proof: dummy skill fail -> output -> fix -> pass,
    no human hand, inside budget. Run: python -m ora_dot.sandbox_dev_loop"""
    def fixer(history: list[RunRecord]) -> dict[str, str]:
        print(f"[fixer/model-call] saw failing output "
              f"({len(history[-1].stdout)} chars), repairing skill.py")
        return {"skill.py": "def add(a, b):\n    return a + b\n"}

    loop = SandboxDevLoop(root=Path(tempfile.gettempdir()) / "ora-dot-forge")
    result = loop.run(
        files={
            "skill.py": "def add(a, b):\n    return a - b\n",
            "test_skill.py": ("from skill import add\n\n"
                              "def test_add():\n    assert add(2, 3) == 5\n"),
        },
        fixer=fixer,
    )
    for record in result.history:
        print(f"[attempt {record.attempt}] exit={record.exit_code} "
              f"timed_out={record.timed_out}")
        print(record.stdout.strip()[-400:])
    print(f"status={result.status} attempts={result.attempts} "
          f"model_calls={result.model_calls} "
          f"elapsed={result.elapsed_seconds:.2f}s "
          f"(caps: {LOCKED_MAX_MODEL_CALLS} calls / "
          f"{LOCKED_MAX_SECONDS}s / {LOCKED_MAX_DISK_BYTES} bytes)")
    return 0 if result.status == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(_dummy_acceptance())
