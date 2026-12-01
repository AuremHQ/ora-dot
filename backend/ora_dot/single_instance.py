"""Single-instance guard for the ORA dot launcher (Agent A1, P0).

The normal launcher (installer/launch-ora-dot.bat) used to start a
second ``python -m ora_dot.main`` blindly whenever it was double-clicked
— even when Dot was already up (for example from the WMI-launched
process the T8 flip left running). Two servers then fight over port
8898 and the SQLite database.

This module is stdlib-only on purpose: the launcher runs it with the
venv python before anything else is imported, so it must never fail
because a third-party package is missing or a config file is broken.

Two layers, both needed:
  1. probe_health() — asks http://127.0.0.1:8898/api/health whether
     Dot is already answering. 200 with a body that says
     {"app": "ora-dot"} means Dot (a bare 200 from another program
     does not count — that is the spoof test); 401 since P0 token auth
     landed also means Dot; any other HTTP status means some other
     program owns the port; connection refused means the port is free.
  2. acquire/release_start_lock() — an atomic claim file in the data
     dir (O_EXCL create) so two launchers clicked at the same instant
     cannot both become the starter. The loser waits for the winner's
     server and attaches to it. A lock is stale 10 minutes after its
     mtime: a Dot start takes at most ~4 minutes (the launcher's own
     health wait), so an older lock can only be left by a launcher that
     died mid-start. claim_start() re-probes the port right after
     claiming, so a server that appeared between the first probe and
     the claim is attached to (or refused) instead of started over.

Exit codes used by the .bat CLI: probe 0 = free, 10 = Dot running,
20 = port owned by something else; claim 0 = claimed, 10 = Dot
appeared while claiming, 20 = port owned by something else,
30 = another launcher is already starting; release 0 always.
"""

import argparse
import http.client
import json
import os
import socket
import time
import urllib.error
import urllib.request
from pathlib import Path

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8898
HEALTH_PATH = "/api/health"
LOCK_FILENAME = "dot-start.lock"
# A Dot start takes at most ~4 minutes (the launcher's health wait).
# A lock older than this can only be left by a launcher that died.
LOCK_STALE_SECONDS = 600
PROBE_TIMEOUT_SECONDS = 2.0

# probe_health() outcomes.
DOT = "dot"          # /api/health answered 200 or 401: Dot is up.
OTHER = "other"      # something answers on the port, but it is not Dot.
REFUSED = "refused"  # nothing is listening on the port.

EXIT_FREE = 0
EXIT_DOT_RUNNING = 10
EXIT_PORT_OTHER = 20
EXIT_CLAIMED = 0
EXIT_ALREADY_STARTING = 30


def default_data_dir() -> Path:
    """Where the start-lock lives.

    The installed launcher sets ORA_DOT_DATA_DIR to the per-user app
    data folder; otherwise fall back to the platform default. This
    deliberately does NOT import ora_dot.config: the guard must work
    even if the app config is broken.
    """
    env = os.environ.get("ORA_DOT_DATA_DIR")
    if env:
        return Path(env)
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA") or str(Path.home())
        return Path(base) / "ORA dot" / "data"
    return Path.home() / ".local" / "share" / "ora-dot" / "data"


def _health_url(host: str, port: int) -> str:
    return f"http://{host}:{port}{HEALTH_PATH}"


def probe_health(host: str = DEFAULT_HOST, port: int = DEFAULT_PORT,
                 timeout: float = PROBE_TIMEOUT_SECONDS) -> str:
    """Is Dot already answering on host:port?

    Returns "dot" (200 with a body that says {"app": "ora-dot"}, or
    401), "other" (the port answers but not as Dot — wrong status, a
    200 without the marker, garbage, or a hang), or "refused"
    (nothing listening). Never raises: an unusable host or port is
    reported as "refused" so the launcher fails safe instead of dying
    with a traceback. The body is read bounded (64 KiB) so a hostile
    listener cannot stall the probe with an endless stream.

    Accepted residuals (R-A1 F2/F3, documented, not fixed — the probe
    has no token to check more with): a foreign program answering 401
    is trusted as Dot (Dot's own 401 body carries no "app" field, so
    no marker is checkable on that path — worst case the launcher
    opens a browser tab to a foreign port, never a second server);
    and the {"app": "ora-dot"} marker itself is spoofable by a
    foreign 200 body (inherent to a marker check — it stops
    accidental listeners, not a deliberate spoof).
    """
    try:
        request = urllib.request.Request(_health_url(host, port))
        with urllib.request.urlopen(request, timeout=timeout) as resp:
            status = resp.status
            body = resp.read(65536) if status == 200 else b""
    except urllib.error.HTTPError as e:
        # The server answered with an HTTP error status — it IS a
        # server, just not necessarily Dot. 401 means Dot with token
        # auth; anything else means something else owns the port.
        return DOT if e.code == 401 else OTHER
    except (urllib.error.URLError, http.client.HTTPException, OSError,
            ValueError, OverflowError, TimeoutError):
        # Connection refused / unreachable / timed out / bad host or
        # port / garbage HTTP: second look below decides refused vs
        # other from whether anything accepts the TCP connection.
        return _refused_or_other(host, port, timeout)
    if status != 200:
        return OTHER
    try:
        data = json.loads(body.decode("utf-8", errors="replace"))
    except (ValueError, UnicodeDecodeError):
        return OTHER
    if not isinstance(data, dict) or data.get("app") != "ora-dot":
        return OTHER
    return DOT


def _refused_or_other(host: str, port: int, timeout: float) -> str:
    """Second look when urlopen failed: did anything accept the TCP
    connection at all? A listener that accepts but never answers HTTP
    is "other" (refuse — never risk a second instance); a refused
    connection is "refused" (free)."""
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return OTHER
    except (OSError, ValueError, OverflowError):
        return REFUSED


def lock_path(data_dir: Path | str | None) -> Path:
    if data_dir is None or str(data_dir) == "":
        raise ValueError("data_dir is required")
    return Path(data_dir) / LOCK_FILENAME


def read_lock(data_dir: Path | str | None) -> dict | None:
    """Parse the start-lock if one exists. Never raises: garbage
    content yields pid/started None with the raw text attached."""
    path = lock_path(data_dir)
    try:
        raw = path.read_text(encoding="utf-8", errors="replace")
    except FileNotFoundError:
        return None
    except OSError:
        return {"pid": None, "started": None, "raw": ""}
    info: dict = {"pid": None, "started": None, "raw": raw}
    for line in raw.splitlines():
        if "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip()
        if key == "pid":
            try:
                info["pid"] = int(value)
            except ValueError:
                pass
        elif key == "started":
            try:
                info["started"] = float(value)
            except ValueError:
                pass
    return info


def _write_lock(path: Path) -> None:
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    try:
        os.write(fd, f"pid={os.getpid()}\nstarted={time.time()}\n".encode())
    finally:
        os.close(fd)


def acquire_start_lock(data_dir: Path | str | None,
                       stale_seconds: int = LOCK_STALE_SECONDS) -> bool:
    """Atomically claim the start-lock. True when this process holds
    it; False when another launcher already holds a fresh one. A lock
    older than stale_seconds is taken over (its launcher died
    mid-start). Creates the data dir when it does not exist yet."""
    path = lock_path(data_dir)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
    except OSError:
        # The data dir cannot be created (e.g. it sits under a regular
        # file): fail safe like _write_lock failures do, never raise a
        # traceback out of the guard (R-A1 F4).
        return False
    try:
        _write_lock(path)
        return True
    except FileExistsError:
        pass
    except OSError:
        return False
    # A lock already exists: stale (take over) or fresh (step aside)?
    try:
        age = time.time() - path.stat().st_mtime
    except OSError:
        return False
    if age <= stale_seconds:
        return False
    try:
        path.unlink()
    except OSError:
        return False
    try:
        _write_lock(path)
        return True
    except (FileExistsError, OSError):
        # Another launcher won the race to take over the stale lock.
        return False


def release_start_lock(data_dir: Path | str | None) -> bool:
    """Drop the start-lock. True when one was removed, False when
    there was nothing to remove. Never raises except ValueError for
    a missing/empty data_dir (a caller bug)."""
    path = lock_path(data_dir)  # raises ValueError for None/""
    try:
        path.unlink()
    except FileNotFoundError:
        return False
    except OSError:
        return False
    return True


def claim_start(data_dir: Path | str | None,
                host: str = DEFAULT_HOST, port: int = DEFAULT_PORT,
                timeout: float = PROBE_TIMEOUT_SECONDS) -> str:
    """Claim the start-lock, then re-probe the port.

    Returns "claimed" (this launcher is the starter), "already_running"
    (a Dot server appeared between the first probe and the claim —
    the lock is released, attach to it), "port_other" (something else
    grabbed the port in the same window — the lock is released, refuse),
    or "already_starting" (another launcher holds a fresh lock).
    The re-probe closes the TOCTOU window between the launcher's first
    probe and the server start: without it, a server that appears in
    that window would be started over.
    """
    if not acquire_start_lock(data_dir):
        return "already_starting"
    result = probe_health(host, port, timeout)
    if result == REFUSED:
        return "claimed"
    # Something is on the port after all — do not start over it.
    release_start_lock(data_dir)
    return "already_running" if result == DOT else "port_other"


def _build_parser() -> argparse.ArgumentParser:
    # Shared options live on a parent parser so they work AFTER the
    # subcommand (the form the launcher uses: `probe --port 8898`).
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--host", default=DEFAULT_HOST)
    common.add_argument("--port", type=int, default=DEFAULT_PORT)
    common.add_argument("--data-dir", default=None,
                        help="data dir holding the start-lock "
                             "(default: ORA_DOT_DATA_DIR or platform default)")
    common.add_argument("--timeout", type=float,
                        default=PROBE_TIMEOUT_SECONDS)
    parser = argparse.ArgumentParser(
        prog="ora_dot.single_instance",
        description="Single-instance guard for the ORA dot launcher.")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("probe", parents=[common],
                   help="is Dot already running? "
                   "(0 free, 10 Dot, 20 other program)")
    sub.add_parser("claim", parents=[common],
                   help="claim the start-lock and re-probe the port "
                   "(0 claimed, 10 Dot appeared, 20 other program "
                   "took the port, 30 another launcher is starting)")
    sub.add_parser("release", parents=[common],
                   help="drop the start-lock (always 0)")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    data_dir = args.data_dir or default_data_dir()
    if args.command == "probe":
        result = probe_health(args.host, args.port, args.timeout)
        if result == DOT:
            print(f"ORA dot is already running on {args.host}:{args.port}.")
            return EXIT_DOT_RUNNING
        if result == OTHER:
            print(f"Port {args.port} is already in use by another program.")
            return EXIT_PORT_OTHER
        print(f"Port {args.port} is free.")
        return EXIT_FREE
    if args.command == "claim":
        result = claim_start(data_dir, args.host, args.port, args.timeout)
        if result == "claimed":
            print("Start-lock claimed.")
            return EXIT_CLAIMED
        if result == "already_running":
            print(f"ORA dot is already running on {args.host}:{args.port}.")
            return EXIT_DOT_RUNNING
        if result == "port_other":
            print(f"Port {args.port} is already in use by another program.")
            return EXIT_PORT_OTHER
        print("Another ORA dot start is already in progress.")
        return EXIT_ALREADY_STARTING
    if args.command == "release":
        release_start_lock(data_dir)
        print("Start-lock released.")
        return 0
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
