"""F1.5 broker + isolation acceptance (P1/P14).

Forged skill = isolated subprocess; bahar duniya sirf IPC broker se.
Skill process me token zero, manifest-bahar call block, timeout par
process-tree kill proof.
"""
import json

import sys
import textwrap
import threading
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot.skill_broker import (  # noqa: E402
    Manifest, SkillBroker, run_skill,
)

SECRET = "sk-f15-TESTSECRET-9f8e7d6c5b"


def make_broker(tmp_path, **kw):
    root = tmp_path / "allowed"
    root.mkdir(exist_ok=True)
    (root / "note.txt").write_text("hello-root", encoding="utf-8")
    manifest = Manifest(
        name="forged-demo",
        tools=frozenset({"file_read", "file_write", "http_request", "shell_run"}),
        file_roots=(root,),
        domains=frozenset({"api.example.com"}),
        shell_commands=(("echo",),),
        credential_refs={"api": 7},
    )
    seen = {}

    def resolver(login_id):
        assert login_id == 7
        return SECRET

    def http_transport(method, url, headers, body):
        seen["headers"] = dict(headers)
        return 200, {"echo_auth_present": "Authorization" in headers}

    broker = SkillBroker(manifest, credential_resolver=resolver,
                         http_transport=http_transport, **kw)
    return broker, root, seen


def write_skill(tmp_path, code):
    p = tmp_path / "skill.py"
    p.write_text(textwrap.dedent(code), encoding="utf-8")
    return p


IPC_HELPER = '''
import json, sys
def call(tool, args):
    sys.stdout.write(json.dumps({"type": "tool_call", "id": 1,
                                 "tool": tool, "args": args}) + "\\n")
    sys.stdout.flush()
    return json.loads(sys.stdin.readline())
def done(result):
    sys.stdout.write(json.dumps({"type": "result", "result": result}) + "\\n")
    sys.stdout.flush()
'''


def test_manifest_inside_file_read_ok_outside_blocked(tmp_path):
    broker, root, _ = make_broker(tmp_path)
    ok = broker.call("file_read", {"path": str(root / "note.txt")})
    assert ok["ok"] and ok["result"]["content"] == "hello-root"
    outside = tmp_path / "secret.txt"
    outside.write_text("nope", encoding="utf-8")
    blocked = broker.call("file_read", {"path": str(outside)})
    assert not blocked["ok"] and blocked["error"] == "manifest_blocked"
    traversal = broker.call(
        "file_read", {"path": str(root / ".." / "secret.txt")})
    assert not traversal["ok"] and traversal["error"] == "manifest_blocked"


def test_manifest_domain_and_shell_and_tool_blocked(tmp_path):
    broker, _, seen = make_broker(tmp_path)
    bad_domain = broker.call("http_request", {
        "method": "GET", "url": "https://evil.example.net/x",
        "credential": "api"})
    assert not bad_domain["ok"] and bad_domain["error"] == "manifest_blocked"
    assert "headers" not in seen  # transport kabhi chala hi nahi
    bad_shell = broker.call("shell_run", {"argv": ["rm", "-rf", "/"]})
    assert not bad_shell["ok"] and bad_shell["error"] == "manifest_blocked"
    bad_tool = broker.call("browser_open", {"url": "https://api.example.com"})
    assert not bad_tool["ok"] and bad_tool["error"] == "manifest_blocked"
    ok_shell = broker.call("shell_run", {"argv": ["echo", "hi"]})
    assert ok_shell["ok"] and "hi" in ok_shell["result"]["stdout"]


def test_credential_injected_broker_side_never_in_response(tmp_path):
    broker, _, seen = make_broker(tmp_path)
    resp = broker.call("http_request", {
        "method": "GET", "url": "https://api.example.com/v1/me",
        "credential": "api"})
    assert resp["ok"] and resp["result"]["body"]["echo_auth_present"] is True
    assert seen["headers"]["Authorization"] == f"Bearer {SECRET}"
    assert SECRET not in json.dumps(resp)  # IPC response secret-free
    # skill khud header me secret ghusaye / unknown credential mange -> block
    forged = broker.call("http_request", {
        "method": "GET", "url": "https://api.example.com/v1/me",
        "headers": {"Authorization": "Bearer stolen"}})
    assert not forged["ok"] and forged["error"] == "manifest_blocked"
    unknown = broker.call("http_request", {
        "method": "GET", "url": "https://api.example.com/v1/me",
        "credential": "other"})
    assert not unknown["ok"] and unknown["error"] == "manifest_blocked"


def test_secret_masked_in_tool_output(tmp_path):
    broker, root, _ = make_broker(tmp_path)
    (root / "leak.txt").write_text(
        f"token={SECRET} password=hunter2hunter", encoding="utf-8")
    resp = broker.call("file_read", {"path": str(root / "leak.txt")})
    assert resp["ok"]
    assert SECRET not in json.dumps(resp)
    assert "hunter2hunter" not in json.dumps(resp)


def test_rate_limit_per_skill(tmp_path):
    broker, root, _ = make_broker(tmp_path, rate_limit=2, rate_window_s=60)
    for _ in range(2):
        assert broker.call(
            "file_read", {"path": str(root / "note.txt")})["ok"]
    third = broker.call("file_read", {"path": str(root / "note.txt")})
    assert not third["ok"] and third["error"] == "rate_limited"


def test_skill_subprocess_env_has_no_token_and_ipc_works(tmp_path, monkeypatch):
    monkeypatch.setenv("ORA_F15_TOKEN", SECRET)
    monkeypatch.setenv("GITHUB_TOKEN", SECRET)
    broker, root, _ = make_broker(tmp_path)
    skill = write_skill(tmp_path, IPC_HELPER + textwrap.dedent(f'''
        import os
        resp = call("file_read", {{"path": {str(root / "note.txt")!r}}})
        blocked = call("file_read", {{"path": {str(tmp_path / "x.txt")!r}}})
        done({{"env_values": sorted(os.environ.values()),
               "env_keys": sorted(os.environ),
               "content": resp["result"]["content"],
               "blocked": blocked["error"]}})
    '''))
    out = run_skill(skill, broker, timeout_s=10)
    assert out["ok"], out
    assert all(SECRET not in v for v in out["result"]["env_values"])
    assert "ORA_F15_TOKEN" not in out["result"]["env_keys"]
    assert "GITHUB_TOKEN" not in out["result"]["env_keys"]
    assert out["result"]["content"] == "hello-root"
    assert out["result"]["blocked"] == "manifest_blocked"
    assert SECRET not in json.dumps(out)


def test_timeout_kills_process_tree(tmp_path):
    broker, _, _ = make_broker(tmp_path)
    marker = tmp_path / "child-alive.txt"
    skill = write_skill(tmp_path, f'''
        import subprocess, sys, time
        child = (
            "import time,pathlib;"
            "time.sleep(2);"
            "pathlib.Path({str(marker)!r}).write_text('alive')"
        )
        subprocess.Popen([sys.executable, "-c", child])
        time.sleep(60)
    ''')
    start = time.monotonic()
    out = run_skill(skill, broker, timeout_s=1)
    elapsed = time.monotonic() - start
    assert not out["ok"] and out["error"] == "timeout"
    assert elapsed < 10
    time.sleep(3)  # child zinda hota to marker likh deta
    assert not marker.exists(), "process tree kill failed: child still alive"


def test_cancel_kills_process_tree(tmp_path):
    broker, _, _ = make_broker(tmp_path)
    skill = write_skill(tmp_path, "import time\ntime.sleep(60)\n")
    cancel = threading.Event()
    threading.Timer(0.5, cancel.set).start()
    start = time.monotonic()
    out = run_skill(skill, broker, timeout_s=30, cancel_event=cancel)
    assert not out["ok"] and out["error"] == "cancelled"
    assert time.monotonic() - start < 10


def test_default_per_call_timeout_is_30s():
    import inspect
    from ora_dot import skill_broker
    assert skill_broker.DEFAULT_TIMEOUT_S == 30
    assert inspect.signature(run_skill).parameters["timeout_s"].default == 30


def test_broker_error_shape_is_secret_free(tmp_path):
    broker, _, _ = make_broker(tmp_path)
    resp = broker.call("http_request", {
        "method": "GET", "url": f"https://api.example.com/?token={SECRET}",
        "credential": "api"})
    assert SECRET not in json.dumps(resp)
