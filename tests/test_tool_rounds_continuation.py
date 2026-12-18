"""Tool-rounds exhaustion must not dead-end (Dec 16 screenshot).

User asked for one-by-one file bug scan of AuremHQ/Aurem; Dot ran
github_scan_repo, hit max_tool_rounds=5 and replied only
"tool rounds ran out". Chain fixes proven here:
1. batch scan action reads many files in ONE tool call with progress.
2. rounds exhaustion -> final no-tools synthesis reply (findings so
   far + what remains + continuation), never the dead-end line.
3. exhaustion is observed by Sentinel as a waiting job (draft lane
   input), not silently dropped.
"""
import base64
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import agent, github
from ora_dot.config import Settings
from ora_dot.database import Database
from ora_dot.tools import run_tool


class _Stub:
    def __init__(self, routes):
        self.routes = dict(routes)
        self.calls = []

    def request(self, method, url, headers, payload=None):
        self.calls.append((method, url))
        return self.routes.get((method, url), (404, {"message": "NF"}))


def _file_route(path, text):
    url = f"https://api.github.com/repos/AuremHQ/Aurem/contents/{path}"
    return {("GET", url): (200, {
        "type": "file", "name": path.split("/")[-1], "path": path,
        "size": len(text), "encoding": "base64",
        "content": base64.b64encode(text.encode()).decode(),
        "html_url": f"https://github.com/AuremHQ/Aurem/blob/main/{path}"})}


def test_batch_scan_reads_many_files_one_call_with_progress(tmp_path):
    routes = {}
    for i in range(3):
        routes.update(_file_route(f"src/f{i}.py", f"# file {i}\nx={i}\n"))
    stub = _Stub(routes)
    github.set_fake_transport(stub)
    try:
        db = Database(tmp_path / "t.sqlite3")
        settings = Settings(data_dir=tmp_path, workdir=tmp_path)
        r = run_tool(db, settings, "github_scan_repo", {
            "repo": "https://github.com/AuremHQ/Aurem",
            "action": "batch",
            "paths": ["src/f0.py", "src/f1.py", "src/f2.py"]})
    finally:
        github.clear_fake_transport()
    assert r["ok"] is True, r
    assert [f["path"] for f in r["files"]] == [
        "src/f0.py", "src/f1.py", "src/f2.py"]
    assert "x=1" in r["files"][1]["content"]
    assert r["progress"] == {"done": 3, "total": 3, "remaining": 0}


class _AlwaysToolAdapter:
    """Model keeps asking for tools; only a no-tools call answers."""

    def __init__(self, filename):
        self.calls = 0
        self.filename = filename
        self.no_tool_calls = 0

    def chat(self, messages, tools=None, model=None):
        self.calls += 1
        if not tools:
            self.no_tool_calls += 1
            return {"role": "assistant",
                    "content": "Scanned 1 file so far, no bug found. "
                               "Say continue for the remaining files."}
        return {"role": "assistant", "content": "", "tool_calls": [
            {"function": {"name": "read_file",
                          "arguments": {"path": self.filename}}}]}


def test_rounds_exhaustion_synthesizes_instead_of_dead_end(tmp_path):
    db = Database(tmp_path / "t.sqlite3")
    settings = Settings(data_dir=tmp_path, workdir=tmp_path)
    settings.max_tool_rounds = 2
    (tmp_path / "a.py").write_text("x=1\n", encoding="utf-8")
    adapter = _AlwaysToolAdapter("a.py")
    result = agent.run_chat(
        db, settings, adapter,
        "bug scanning one by one file scan kro list bnao bugs ke")
    assert "tool rounds ran out" not in result["reply"]
    assert "continue" in result["reply"].lower()
    assert adapter.no_tool_calls >= 1


def test_rounds_exhaustion_creates_sentinel_waiting_job(tmp_path,
                                                        monkeypatch):
    db = Database(tmp_path / "t.sqlite3")
    settings = Settings(data_dir=tmp_path, workdir=tmp_path)
    settings.sentinel_hooks_enabled = True
    settings.max_tool_rounds = 1
    (tmp_path / "a.py").write_text("x=1\n", encoding="utf-8")
    agent.run_chat(db, settings, _AlwaysToolAdapter("a.py"),
                   "scan kro one by one file")
    from ora_dot import sentinel
    store = sentinel.SentinelStore(tmp_path)
    digest = store.digest()
    titles = [j.get("title", "") for j in digest["waiting"]]
    assert any("tool" in t.lower() and "round" in t.lower()
               for t in titles), digest
