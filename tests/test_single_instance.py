"""Tests for the launcher single-instance guard (Agent A1, P0).

The normal launcher (installer/launch-ora-dot.bat) must never start a
second Dot server when one is already running — Teji's PC is currently
running Dot from a WMI-launched process, and a double-click on the
launcher today would blindly start a second `python -m ora_dot.main`.

The guard lives in backend/ora_dot/single_instance.py (stdlib only, so
the launcher can run it with the venv python before anything else):
  - probe_health(): is 127.0.0.1:8898 already answering as Dot?
  - acquire/release_start_lock(): an atomic claim in the data dir so
    two launchers clicked at the same instant cannot both become the
    starter. A lock is stale 10 minutes after its mtime — a Dot start
    takes at most ~4 minutes (the launcher's own health wait), so an
    older lock can only be left by a launcher that died mid-start.
  - a tiny CLI (probe / claim / release) the .bat branches on.

These tests use REAL sockets, a REAL local HTTP server and REAL
filesystem locks — no stubs standing in for the thing being tested.
"""

import json
import os
import socket
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import single_instance as si  # noqa: E402


# ---------------------------------------------------------------- helpers

def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


class _Handler(BaseHTTPRequestHandler):
    status = 200

    def do_GET(self):
        if self.path == "/api/health":
            # The real Dot health body (backend/ora_dot/api/__init__.py).
            body = json.dumps({"status": "ok", "app": "ora-dot",
                               "model": "qwen3:8b"}).encode()
            self.send_response(self.status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        else:
            self.send_response(404)
            self.end_headers()

    def log_message(self, *args):  # keep test output clean
        pass


def _serve_body(body: bytes, status: int, port: int):
    """A listener that answers /api/health with an exact body."""

    class H(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(status)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    return _serve(H, port)


class _SilentHandler(_Handler):
    """Accepts the connection and never answers — a hung listener."""

    def do_GET(self):
        time.sleep(30)


class _GarbageHandler(BaseHTTPRequestHandler):
    """Accepts the connection and speaks garbage, not HTTP."""

    def handle_one_request(self):
        try:
            self.connection.sendall(b"this is not http at all\r\n")
            self.connection.close()
        except OSError:
            pass

    def log_message(self, *args):
        pass


def _serve(handler_cls, port):
    server = ThreadingHTTPServer(("127.0.0.1", port), handler_cls)
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    return server


# ---------------------------------------------------------------- probe

def test_probe_dot_200():
    port = _free_port()
    server = _serve(_Handler, port)
    try:
        assert si.probe_health(port=port) == "dot"
    finally:
        server.shutdown()


def test_probe_dot_401():
    port = _free_port()

    class H401(_Handler):
        status = 401

    server = _serve(H401, port)
    try:
        # 401 since P0 token auth landed also proves Dot is listening.
        assert si.probe_health(port=port) == "dot"
    finally:
        server.shutdown()


def test_probe_other_status_404_and_500():
    port = _free_port()

    class H404(_Handler):
        status = 404

    server = _serve(H404, port)
    try:
        assert si.probe_health(port=port) == "other"
    finally:
        server.shutdown()
    port = _free_port()

    class H500(_Handler):
        status = 500

    server = _serve(H500, port)
    try:
        assert si.probe_health(port=port) == "other"
    finally:
        server.shutdown()


def test_probe_dot_200_with_marker():
    port = _free_port()
    server = _serve_body(b'{"status": "ok", "app": "ora-dot"}', 200, port)
    try:
        assert si.probe_health(port=port) == "dot"
    finally:
        server.shutdown()


def test_probe_dot_200_without_marker_is_other():
    # A bare 200 from another program must NOT count as Dot — the
    # marker is what stops a foreign listener from spoofing the probe.
    port = _free_port()
    server = _serve_body(b'{"ok": true}', 200, port)
    try:
        assert si.probe_health(port=port) == "other"
    finally:
        server.shutdown()


def test_probe_dot_200_wrong_app_is_other():
    port = _free_port()
    server = _serve_body(
        b'{"status": "ok", "app": "something-else"}', 200, port)
    try:
        assert si.probe_health(port=port) == "other"
    finally:
        server.shutdown()


def test_probe_dot_200_garbage_body_is_other():
    port = _free_port()
    server = _serve_body(b'not json at all', 200, port)
    try:
        assert si.probe_health(port=port) == "other"
    finally:
        server.shutdown()


def test_probe_refused_when_nothing_listening():
    assert si.probe_health(port=_free_port()) == "refused"


def test_probe_garbage_listener_is_other_not_dot():
    port = _free_port()
    server = _serve(_GarbageHandler, port)
    try:
        assert si.probe_health(port=port, timeout=2.0) == "other"
    finally:
        server.shutdown()


def test_probe_hung_listener_is_other_not_free():
    # A listener that never answers must NOT be read as "free" — the
    # safe direction is to refuse rather than risk a second instance.
    port = _free_port()
    server = _serve(_SilentHandler, port)
    try:
        assert si.probe_health(port=port, timeout=0.5) == "other"
    finally:
        server.shutdown()


def test_probe_localhost_hostname_works():
    port = _free_port()
    server = _serve(_Handler, port)
    try:
        assert si.probe_health(host="localhost", port=port) == "dot"
    finally:
        server.shutdown()


def test_probe_invalid_ports_never_raise():
    # 0, negative and huge ports are caller bugs — the probe must fail
    # safe (treated as nothing listening) instead of crashing the
    # launcher with a traceback.
    assert si.probe_health(port=0) == "refused"
    assert si.probe_health(port=-1) == "refused"
    assert si.probe_health(port=99999) == "refused"


def test_probe_invalid_hosts_never_raise():
    # Invalid hosts must never crash the probe. The exact answer
    # depends on the machine's resolver: this VM's filtered DNS
    # sinkholes unresolvable names to an address that accepts TCP
    # (so "other"), while a normal resolver fails the lookup
    # (so "refused"). Either way it is safe and it must not raise.
    # The strict "refused" case is covered by 127.0.0.1 + free port.
    assert si.probe_health(host="256.256.256.256", port=8898) in (
        "refused", "other")
    assert si.probe_health(host="ünïcode.invalid", port=8898) in (
        "refused", "other")


# ---------------------------------------------------------------- lock

def test_lock_acquire_release_roundtrip(tmp_path):
    assert si.acquire_start_lock(tmp_path) is True
    assert si.acquire_start_lock(tmp_path) is False  # already held
    assert si.release_start_lock(tmp_path) is True
    assert si.acquire_start_lock(tmp_path) is True  # free again
    assert si.release_start_lock(tmp_path) is True
    assert si.release_start_lock(tmp_path) is False  # idempotent


def test_lock_file_content_names_pid(tmp_path):
    assert si.acquire_start_lock(tmp_path) is True
    info = si.read_lock(tmp_path)
    assert info is not None
    assert info["pid"] == os.getpid()
    assert info["started"] is not None
    assert info["started"] <= time.time()
    si.release_start_lock(tmp_path)


def test_lock_fresh_blocks_and_stale_is_taken_over(tmp_path):
    assert si.acquire_start_lock(tmp_path) is True
    # Fresh lock (just created): a second launcher must not steal it.
    assert si.acquire_start_lock(tmp_path) is False
    # A lock older than the stale window can only be left by a launcher
    # that died mid-start — taking it over is safe.
    lock = tmp_path / si.LOCK_FILENAME
    old = time.time() - si.LOCK_STALE_SECONDS - 60
    os.utime(lock, (old, old))
    assert si.acquire_start_lock(tmp_path) is True
    si.release_start_lock(tmp_path)


def test_lock_stale_boundary(tmp_path):
    assert si.acquire_start_lock(tmp_path) is True
    lock = tmp_path / si.LOCK_FILENAME
    now = time.time()
    # 1 second inside the window: still fresh, still blocks.
    os.utime(lock, (now - si.LOCK_STALE_SECONDS + 1,
                    now - si.LOCK_STALE_SECONDS + 1))
    assert si.acquire_start_lock(tmp_path) is False
    # 1 second past the window: stale, taken over.
    os.utime(lock, (now - si.LOCK_STALE_SECONDS - 1,
                    now - si.LOCK_STALE_SECONDS - 1))
    assert si.acquire_start_lock(tmp_path) is True
    si.release_start_lock(tmp_path)


def test_lock_garbage_content_never_raises(tmp_path):
    lock = tmp_path / si.LOCK_FILENAME
    lock.write_bytes(b"\x00\xff not json not key=value \n", )
    info = si.read_lock(tmp_path)
    assert info is not None
    assert info["pid"] is None
    assert info["started"] is None
    # Garbage content does not change the rule: fresh by mtime blocks.
    assert si.acquire_start_lock(tmp_path) is False
    old = time.time() - si.LOCK_STALE_SECONDS - 60
    os.utime(lock, (old, old))
    assert si.acquire_start_lock(tmp_path) is True
    si.release_start_lock(tmp_path)


def test_lock_creates_missing_data_dir(tmp_path):
    missing = tmp_path / "deep" / "nested" / "data"
    assert not missing.exists()
    assert si.acquire_start_lock(missing) is True
    assert (missing / si.LOCK_FILENAME).is_file()
    si.release_start_lock(missing)


def test_lock_data_dir_under_file_never_raises(tmp_path):
    # A1-FIX (R-A1 F4, Low, Dec 1): when the data dir sits under a
    # regular file, mkdir raised NotADirectoryError out of
    # acquire_start_lock — the CLI died with a traceback and the .bat
    # fail-opened with the guard skipped. The guard must fail safe:
    # return False, never raise.
    blocker = tmp_path / "blocker"
    blocker.write_text("not a directory", encoding="utf-8")
    bad_dir = blocker / "data"
    assert si.acquire_start_lock(bad_dir) is False
    # The claim path must fail safe too — no traceback escapes, and
    # the CLI reports "already starting" (exit 30) instead of dying.
    assert si.claim_start(bad_dir, port=_free_port()) == "already_starting"
    assert si.main(["claim", "--port", str(_free_port()),
                    "--data-dir", str(bad_dir)]) == 30


def test_lock_unicode_data_dir(tmp_path):
    uni = tmp_path / "öra-döt-dätä"
    assert si.acquire_start_lock(uni) is True
    assert si.release_start_lock(uni) is True


def test_lock_rejects_none_and_empty_data_dir():
    with pytest.raises(ValueError):
        si.acquire_start_lock(None)
    with pytest.raises(ValueError):
        si.acquire_start_lock("")
    with pytest.raises(ValueError):
        si.release_start_lock(None)


def test_lock_read_missing_is_none(tmp_path):
    assert si.read_lock(tmp_path) is None
    assert si.release_start_lock(tmp_path) is False


def test_lock_race_exactly_one_winner(tmp_path):
    # Eight launchers clicked at the same instant: exactly one may
    # become the starter. The atomic O_EXCL create decides, not luck.
    results = []
    barrier = threading.Barrier(8)

    def _try():
        barrier.wait(timeout=10)
        results.append(si.acquire_start_lock(tmp_path))

    threads = [threading.Thread(target=_try) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)
    assert results.count(True) == 1
    assert results.count(False) == 7
    si.release_start_lock(tmp_path)


def test_lock_duplicate_claim_after_release_race(tmp_path):
    # Claim, release, claim again in a tight loop: no window where two
    # holders coexist.
    for _ in range(50):
        assert si.acquire_start_lock(tmp_path) is True
        assert si.acquire_start_lock(tmp_path) is False
        assert si.release_start_lock(tmp_path) is True


# ---------------------------------------------------------------- claim

def test_claim_happy_path(tmp_path):
    assert si.claim_start(tmp_path, port=_free_port()) == "claimed"
    assert (tmp_path / si.LOCK_FILENAME).is_file()
    si.release_start_lock(tmp_path)


def test_claim_server_appears_after_probe(tmp_path):
    # TOCTOU: the first probe said free, then a Dot server appeared
    # before the claim. The claim must attach, not start over it —
    # and must not leave the lock behind.
    port = _free_port()
    assert si.probe_health(port=port) == "refused"
    server = _serve(_Handler, port)
    try:
        assert si.claim_start(tmp_path, port=port) == "already_running"
        assert not (tmp_path / si.LOCK_FILENAME).exists()
    finally:
        server.shutdown()


def test_claim_foreign_appears_after_probe(tmp_path):
    port = _free_port()
    assert si.probe_health(port=port) == "refused"

    class H404(_Handler):
        status = 404

    server = _serve(H404, port)
    try:
        assert si.claim_start(tmp_path, port=port) == "port_other"
        assert not (tmp_path / si.LOCK_FILENAME).exists()
    finally:
        server.shutdown()


def test_claim_lock_held_is_already_starting(tmp_path):
    assert si.acquire_start_lock(tmp_path) is True
    assert si.claim_start(tmp_path, port=_free_port()) == "already_starting"
    si.release_start_lock(tmp_path)


# ---------------------------------------------------------------- CLI

def test_cli_probe_exit_codes(tmp_path):
    port = _free_port()
    server = _serve(_Handler, port)
    try:
        assert si.main(["probe", "--port", str(port)]) == 10  # dot
    finally:
        server.shutdown()
    assert si.main(["probe", "--port", str(_free_port())]) == 0  # free
    port = _free_port()

    class H404(_Handler):
        status = 404

    server = _serve(H404, port)
    try:
        assert si.main(["probe", "--port", str(port)]) == 20  # other
    finally:
        server.shutdown()


def test_cli_claim_release_exit_codes(tmp_path):
    # Explicit free port: the default 8898 is taken on a PC where Dot
    # is running, which would make this test attach instead of claim.
    port = str(_free_port())
    d = str(tmp_path)
    assert si.main(["claim", "--port", port, "--data-dir", d]) == 0
    assert si.main(["claim", "--port", port, "--data-dir", d]) == 30
    assert si.main(["release", "--data-dir", d]) == 0
    assert si.main(["claim", "--port", port, "--data-dir", d]) == 0
    assert si.main(["release", "--data-dir", d]) == 0


def test_cli_claim_dot_appeared_exits_10(tmp_path):
    port = _free_port()
    server = _serve(_Handler, port)
    try:
        assert si.main(["claim", "--port", str(port),
                        "--data-dir", str(tmp_path)]) == 10
        assert not (tmp_path / si.LOCK_FILENAME).exists()
    finally:
        server.shutdown()


def test_cli_claim_foreign_exits_20(tmp_path):
    port = _free_port()

    class H404(_Handler):
        status = 404

    server = _serve(H404, port)
    try:
        assert si.main(["claim", "--port", str(port),
                        "--data-dir", str(tmp_path)]) == 20
        assert not (tmp_path / si.LOCK_FILENAME).exists()
    finally:
        server.shutdown()


def test_cli_data_dir_from_env(tmp_path, monkeypatch):
    monkeypatch.setenv("ORA_DOT_DATA_DIR", str(tmp_path))
    port = str(_free_port())
    assert si.main(["claim", "--port", port]) == 0
    assert (tmp_path / si.LOCK_FILENAME).is_file()
    assert si.main(["release"]) == 0


def test_cli_unknown_command_exits_2(capsys):
    with pytest.raises(SystemExit) as exc:
        si.main(["bogus"])
    assert exc.value.code == 2


def test_cli_bad_port_never_raises():
    assert si.main(["probe", "--port", "99999"]) == 0


def test_cli_as_module_subprocess(tmp_path):
    # The .bat runs it as `python -m ora_dot.single_instance probe` —
    # prove that exact invocation works from a real interpreter.
    env = dict(os.environ)
    env["PYTHONPATH"] = str(Path(__file__).resolve().parents[1] / "backend")
    r = subprocess.run(
        [sys.executable, "-m", "ora_dot.single_instance", "probe",
         "--port", str(_free_port())],
        capture_output=True, text=True, env=env, timeout=30, check=False)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "free" in r.stdout.lower()


# ---------------------------------------------------------------- full flow

def test_full_flow_as_the_bat_sequences_it(tmp_path):
    """probe -> claim -> start (fake server) -> probe -> release,
    exactly as launch-ora-dot.bat will sequence it."""
    port = _free_port()
    # 1. Nothing running: probe says free.
    assert si.probe_health(port=port) == "refused"
    # 2. Claim the start lock.
    assert si.acquire_start_lock(tmp_path) is True
    # 3. A second launcher now sees the lock, not a free port.
    assert si.acquire_start_lock(tmp_path) is False
    # 4. The server comes up (the fake one stands in for uvicorn).
    server = _serve(_Handler, port)
    try:
        assert si.probe_health(port=port) == "dot"
        # 5. Launcher releases the lock once health answers.
        assert si.release_start_lock(tmp_path) is True
        # 6. A later launcher now attaches instead of starting.
        assert si.probe_health(port=port) == "dot"
    finally:
        server.shutdown()
