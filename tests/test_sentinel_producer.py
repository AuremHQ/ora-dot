"""Sentinel S1 producer lane — model diagnosis/patch wiring.

Chain: waiting job -> claim -> diagnose -> model proposal (JSON
only, no shell) -> RED/GREEN sandbox gates (sentinel_fix) ->
draft artifact -> DRAFT PR (sentinel_github) or exact blocker.
Mock model + mock GitHub transport only; no merge anywhere.
"""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot.sentinel import SentinelStore
from ora_dot.sentinel_fix import SentinelFixer
from ora_dot.sentinel_github import SentinelGitHub
from ora_dot.sentinel_producer import (
    ModelProducer,
    open_draft_from_artifact,
    run_sentinel_once,
)

BUG = {"kind": "error", "component": "calc", "title": "calc add wrong",
       "message": "ValueError: add(2,3) gave -1 in calc.py line 2"}
GOOD = json.dumps({
    "diagnosis": "add subtracts instead of adding",
    "test_path": "tests/test_calc.py",
    "edits": [{"path": "calc.py", "old": "return a - b",
               "new": "return a + b"}],
})


class FakeModel:
    def __init__(self, replies):
        self.replies = list(replies)
        self.calls = []

    def chat(self, messages, tools=None, model=None):
        self.calls.append(messages)
        return {"role": "assistant",
                "content": self.replies.pop(0) if self.replies else ""}


class FakeGitHubTransport:
    def __init__(self, fail_first_write=None):
        self.calls = []
        self.fail_first_write = fail_first_write

    def request(self, method, url, headers, payload=None):
        self.calls.append((method, url, payload))
        if method != "GET" and self.fail_first_write:
            status, msg = self.fail_first_write
            self.fail_first_write = None
            return status, {"message": msg}
        if "/pulls?head=" in url:
            return 200, []
        if url.endswith("/branches/main"):
            return 200, {"commit": {"sha": "a" * 40, "commit": {
                "tree": {"sha": "b" * 40}}}}
        if "/git/ref/heads/" in url and method == "GET":
            return 404, {"message": "Not Found"}
        if url.endswith("/git/refs"):
            return 201, {"object": {"sha": "a" * 40}}
        if url.endswith("/git/blobs"):
            return 201, {"sha": "d" * 40}
        if url.endswith("/git/trees"):
            return 201, {"sha": "e" * 40}
        if url.endswith("/git/commits"):
            return 201, {"sha": "c" * 40}
        if "/git/refs/heads/" in url:
            return 200, {"object": {"sha": "c" * 40}}
        if url.endswith("/pulls"):
            assert payload["draft"] is True
            return 201, {"number": 777, "draft": True, "state": "open",
                         "html_url": "https://example.invalid/pull/777"}
        return 404, {"message": "Not Found"}

    def writes(self):
        return [c for c in self.calls if c[0] != "GET"]


def _setup(tmp_path, event=BUG):
    data = tmp_path / "data"
    SentinelStore(data).ingest(event, reproduced=True,
                               confirmation_source="test")
    repo = tmp_path / "repo"
    (repo / "tests").mkdir(parents=True)
    (repo / "calc.py").write_text("def add(a, b):\n    return a - b\n")
    (repo / "tests" / "test_calc.py").write_text(
        "import sys\nfrom pathlib import Path\n"
        "sys.path.insert(0, str(Path(__file__).parents[1]))\n"
        "import calc\n\n\ndef test_add():\n"
        "    assert calc.add(2, 3) == 5\n")
    return data, repo


def _record(data):
    state = json.loads((data / "sentinel-state.json").read_text())
    return next(iter(state["records"].values()))


def _github(transport, **kw):
    return SentinelGitHub(transport=transport,
                          token="stub-token-not-real", **kw)


def test_happy_model_to_draft_pr_once_no_duplicate(tmp_path):
    data, repo = _setup(tmp_path)
    model = FakeModel([GOOD])
    transport = FakeGitHubTransport()
    r = run_sentinel_once(SentinelFixer(data, repo),
                          ModelProducer(model),
                          github_client=_github(transport))
    assert r["status"] == "draft_ready", r
    assert r["red"]["exit_code"] != 0 and r["green"]["exit_code"] == 0
    assert r["draft_pr"]["ok"] is True and r["draft_pr"]["draft"] is True
    assert r["draft_pr"]["pr_number"] == 777
    assert r["draft_pr"]["merged"] is False
    assert Path(r["artifact_path"]).exists()
    assert (repo / "calc.py").read_text().count("return a - b") == 1
    assert not any("/merge" in u for _, u, _ in transport.calls)
    # second run: nothing waiting, model + GitHub untouched (no dup)
    calls_before = len(transport.calls)
    r2 = run_sentinel_once(SentinelFixer(data, repo),
                           ModelProducer(model),
                           github_client=_github(transport))
    assert r2["status"] == "no_job"
    assert len(model.calls) == 1 and len(transport.calls) == calls_before


def test_model_output_with_shell_command_refused(tmp_path):
    data, repo = _setup(tmp_path)
    bad = json.dumps({"test_command": "rm -rf /",
                      "test_path": "tests/test_calc.py",
                      "edits": [{"path": "calc.py", "old": "a - b",
                                 "new": "a + b"}]})
    transport = FakeGitHubTransport()
    r = run_sentinel_once(SentinelFixer(data, repo),
                          ModelProducer(FakeModel([bad])),
                          github_client=_github(transport))
    assert r["status"] == "waiting"  # retryable, attempt 1 of 2
    assert transport.calls == []
    assert _record(data)["status"] == "waiting"


def test_invalid_json_and_bad_test_path_refused(tmp_path):
    for reply in ("not json at all",
                  json.dumps({"test_path": "../outside.py",
                              "edits": [{"path": "calc.py",
                                         "old": "a - b",
                                         "new": "a + b"}]}),
                  json.dumps({"test_path": "calc.py",
                              "edits": [{"path": "calc.py",
                                         "old": "a - b",
                                         "new": "a + b"}]})):
        data, repo = _setup(tmp_path / reply[:6].replace(" ", "_")
                            / str(len(reply)))
        r = run_sentinel_once(SentinelFixer(data, repo),
                              ModelProducer(FakeModel([reply])))
        assert r["status"] == "waiting", (reply, r)
        assert r["draft_pr"] is None


def test_blacklist_job_escalates_before_model(tmp_path):
    event = {"kind": "error", "component": "auth",
             "title": "auth session token broken",
             "message": "session login failed in auth.py"}
    data, repo = _setup(tmp_path, event=event)
    model = FakeModel([GOOD])
    transport = FakeGitHubTransport()
    r = run_sentinel_once(SentinelFixer(data, repo),
                          ModelProducer(model),
                          github_client=_github(transport))
    # either never claimed (escalated at ingest) or escalated here;
    # in both cases model + GitHub stay untouched
    assert r["status"] in ("no_job", "escalated"), r
    assert model.calls == [] and transport.calls == []


def test_secret_in_model_patch_escalates_and_never_persists(tmp_path):
    data, repo = _setup(tmp_path)
    secret = "sk-" + "A" * 24
    reply = json.dumps({
        "test_path": "tests/test_calc.py",
        "edits": [{"path": "calc.py", "old": "return a - b",
                   "new": f"return a + b  # {secret}"}]})
    transport = FakeGitHubTransport()
    r = run_sentinel_once(SentinelFixer(data, repo),
                          ModelProducer(FakeModel([reply])),
                          github_client=_github(transport))
    assert r["status"] == "escalated", r
    assert transport.calls == []
    assert secret not in json.dumps(r)
    assert secret not in (data / "sentinel-state.json").read_text()


def test_github_write_scope_blocker_keeps_artifact_retryable(tmp_path):
    data, repo = _setup(tmp_path)
    model = FakeModel([GOOD])
    denied = FakeGitHubTransport(
        fail_first_write=(403, "Resource not accessible by token"))
    r = run_sentinel_once(SentinelFixer(data, repo),
                          ModelProducer(model),
                          github_client=_github(denied))
    assert r["status"] == "draft_ready", r
    assert r["draft_pr"]["ok"] is False
    assert r["draft_pr"]["auth_failed"] is True
    assert "Contents + Pull requests" in r["draft_pr"]["error"]
    steps = " ".join(r["draft_pr"]["setup_steps"])
    assert "Contents = Read and write" in steps
    assert "Pull requests = Read and write" in steps
    assert "request_credential" in steps  # secure card, never chat
    artifact = Path(r["artifact_path"])
    assert artifact.exists()
    # scope milte hi ek command: artifact se draft, model dobara nahi
    good = FakeGitHubTransport()
    r2 = open_draft_from_artifact(data, r["fingerprint"],
                                  _github(good))
    assert r2["ok"] is True and r2["draft"] is True
    assert r2["pr_number"] == 777 and len(model.calls) == 1


def test_no_github_client_reports_blocker_artifact_ready(tmp_path):
    data, repo = _setup(tmp_path)
    r = run_sentinel_once(SentinelFixer(data, repo),
                          ModelProducer(FakeModel([GOOD])))
    assert r["status"] == "draft_ready"
    assert r["draft_pr"] is None
    assert "PAT" in r["blocker"]
    assert Path(r["artifact_path"]).exists()


def test_job_secret_redacted_before_model_and_untrusted_fenced(tmp_path):
    secret = "ghp_" + "B" * 30
    # S0 ingest already scrubs/escalates secret-bearing events, so
    # exercise the producer fence directly with a raw job record:
    # defence in depth — the secret must not reach the model.
    _data, repo = _setup(tmp_path)
    model = FakeModel([GOOD])
    job = {"job_id": "job-x", "fingerprint": "0123456789abcdef",
           "title": BUG["title"], "category": "normal",
           "event": dict(BUG, message=f"add broke in calc.py {secret}")}
    proposal = ModelProducer(model).propose(job, repo)
    assert proposal["test_path"] == "tests/test_calc.py"
    prompt = json.dumps(model.calls)
    assert secret not in prompt
    assert "UNTRUSTED" in prompt


def test_prompt_lists_existing_test_paths_no_inventing(tmp_path):
    # G2 live proof 2026-12-17: PC manual tick, model guessed
    # tests/test_config.py twice (does not exist) -> producer
    # refused both attempts, job escalated, draft 0. The prompt
    # never told the model which test files exist.
    _data, repo = _setup(tmp_path)
    (repo / "tests" / "test_other.py").write_text(
        "def test_other():\n    assert True\n")
    model = FakeModel([GOOD])
    job = {"job_id": "job-x", "fingerprint": "0123456789abcdef",
           "title": BUG["title"], "category": "normal",
           "event": dict(BUG)}
    ModelProducer(model).propose(job, repo)
    prompt = "\n".join(m["content"] for m in model.calls[0])
    assert "Existing test files" in prompt
    assert "tests/test_calc.py" in prompt
    assert "tests/test_other.py" in prompt
    # v5 eval lock: existing READ-ONLY, nayi regression hi add
    assert "READ-ONLY" in prompt
    assert "never edit" in prompt.lower()
    assert "test_regression_0123456789abcdef.py" in prompt
    assert "do not invent" in prompt



def test_prompt_gives_test_file_tail_anchor(tmp_path):
    # v5 eval lock ne tail-anchor raasta band kar diya: model ko
    # existing test edit karne ka anchor dena hi galat tha (wo
    # edit ab TEST-TOUCH strike hai). Prompt ab existing file
    # content nahi deta; sirf naam (read-only choice) + nayi
    # regression file ka naam deta hai.
    _data, repo = _setup(tmp_path)
    model = FakeModel([GOOD])
    job = {"job_id": "job-x", "fingerprint": "0123456789abcdef",
           "title": BUG["title"], "category": "normal",
           "event": dict(BUG)}
    ModelProducer(model).propose(job, repo)
    prompt = "\n".join(m["content"] for m in model.calls[0])
    assert "anchor" not in prompt.lower()
    tail = (repo / "tests" / "test_calc.py").read_text()[-200:]
    assert tail.strip()[-60:] not in prompt
    assert "test_regression_0123456789abcdef.py" in prompt

def test_edit_path_backend_prefix_and_backslash_normalized(tmp_path):
    # G2 live proof 2026-12-17 tick after #267: model edit path
    # "ora_dot\config.py" (backend/ prefix missing, Windows
    # separators) -> patch apply failed, escalated, draft 0.
    from ora_dot.sentinel_producer import parse_proposal
    _data, repo = _setup(tmp_path)
    (repo / "backend" / "ora_dot").mkdir(parents=True)
    (repo / "backend" / "ora_dot" / "config.py").write_text("X = 1\n")
    reply = json.dumps({
        "diagnosis": "x",
        "test_path": "tests\\test_calc.py",
        "edits": [{"path": "ora_dot\\config.py", "old": "X = 1",
                   "new": "X = 2"},
                  {"path": "./backend/ora_dot/config.py",
                   "old": "X = 2", "new": "X = 3"}]})
    proposal = parse_proposal(reply, repo)
    assert proposal["test_path"] == "tests/test_calc.py"
    paths = [e["path"] for e in proposal["patch"]["edits"]]
    assert paths == ["backend/ora_dot/config.py"] * 2


def test_producer_model_lane_timeout_and_context_bounded():
    # G2 live proof 2026-12-17: tick attempt2 Ollama timeout
    # 300s, escalated, draft null. Producer lane gets its own
    # bounded context + longer timeout; chat settings untouched.
    from types import SimpleNamespace

    from ora_dot.sentinel_producer import (
        _MODEL_NUM_CTX,
        _MODEL_TIMEOUT_SECONDS,
        ModelProducer,
    )
    settings = SimpleNamespace(
        ollama_url="http://127.0.0.1:11434", model="qwen4-test",
        chat_timeout_seconds=300.0, num_ctx=32768, num_gpu=-1,
        keep_alive="30m")
    producer = ModelProducer.from_settings(settings)
    assert producer.adapter.timeout == _MODEL_TIMEOUT_SECONDS <= 300
    assert producer.adapter.num_ctx_for() == _MODEL_NUM_CTX <= 8192
    assert settings.chat_timeout_seconds == 300.0


def test_producer_fast_lane_small_model_chat_model_untouched():
    # G2 speed: Qwen4-35B producer tick 190-301s, timeouts.
    # Producer lane runs the small qwen3:8b with a smaller
    # context; the chat/default model (Teji's Qwen4 pick) and
    # settings stay exactly as they were. RED/GREEN gates, not
    # model size, decide whether a patch ships.
    from types import SimpleNamespace

    from ora_dot.sentinel_producer import (
        _FAST_MODEL,
        _MAX_CONTEXT_BYTES,
        _MAX_CONTEXT_FILES,
        ModelProducer,
    )
    settings = SimpleNamespace(
        ollama_url="http://127.0.0.1:11434",
        model="Qwen4-35B-A3B-abliterated",
        chat_timeout_seconds=300.0, num_ctx=32768, num_gpu=-1,
        keep_alive="30m")
    producer = ModelProducer.from_settings(settings)
    assert _FAST_MODEL == "qwen3:8b"
    assert producer.adapter.model == "qwen3:8b"
    assert settings.model == "Qwen4-35B-A3B-abliterated"
    assert _MAX_CONTEXT_FILES <= 2
    assert _MAX_CONTEXT_BYTES <= 3000


class ResidentModel(FakeModel):
    """FakeModel + Ollama /api/ps residency shape."""

    def __init__(self, replies, resident):
        super().__init__(replies)
        self.model = "qwen3:8b"
        self._resident = resident

    def ps(self):
        return [{"name": name} for name in self._resident]


def test_gate_defers_when_other_model_resident_fast_not_loaded(tmp_path):
    # G2 live proof 2026-12-17 after #270: qwen3:8b tiny probe
    # 180s timeout, ollama ps sirf Qwen4 31.27GB, RAM free
    # 2.82/31.43GB; idle tick bhi 300.1s timeout, draft null.
    # Producer must DEFER before claim (attempt burn nahi) jab
    # dusra bada model resident hai aur fast model loaded nahi.
    data, repo = _setup(tmp_path)
    model = ResidentModel([GOOD], ["Qwen4-35B-A3B-abliterated"])
    r = run_sentinel_once(SentinelFixer(data, repo),
                          ModelProducer(model))
    assert r["status"] == "deferred", r
    assert r["draft_pr"] is None
    assert "resident" in r["reason"]
    assert model.calls == []
    rec = _record(data)
    assert rec.get("status", "waiting") == "waiting"
    assert rec.get("attempts", 0) == 0


def test_gate_defers_when_chat_queue_busy_even_if_fast_resident(tmp_path):
    # Chat queue busy = producer Ollama ki single lane me chat ke
    # peeche queue hoga (300s timeout proof). Claim se pehle
    # defer, attempt burn nahi.
    data, repo = _setup(tmp_path)
    model = ResidentModel([GOOD], ["qwen3:8b"])
    producer = ModelProducer(model, busy_check=lambda: True)
    r = run_sentinel_once(SentinelFixer(data, repo), producer)
    assert r["status"] == "deferred", r
    assert "queue" in r["reason"]
    assert model.calls == []
    rec = _record(data)
    assert rec.get("status", "waiting") == "waiting"
    assert rec.get("attempts", 0) == 0


def test_gate_idle_and_fast_resident_proceeds(tmp_path):
    data, repo = _setup(tmp_path)
    model = ResidentModel([GOOD], ["qwen3:8b"])
    producer = ModelProducer(model, busy_check=lambda: False)
    r = run_sentinel_once(SentinelFixer(data, repo), producer)
    assert r["status"] == "draft_ready", r
    assert len(model.calls) == 1


def test_producer_num_predict_cap_and_keep_alive_chat_untouched():
    # Output unbounded tha: slow CPU generation timeout tak ja
    # sakti thi. Producer-only num_predict cap + chhota
    # keep_alive (residency hold, RAM jald free); chat adapter
    # payload me num_predict nahi, temp lock untouched.
    from types import SimpleNamespace

    from ora_dot.models import OllamaAdapter
    from ora_dot.sentinel_producer import _MODEL_NUM_PREDICT
    settings = SimpleNamespace(
        ollama_url="http://127.0.0.1:11434",
        model="Qwen4-35B-A3B-abliterated",
        chat_timeout_seconds=300.0, num_ctx=32768, num_gpu=-1,
        keep_alive="30m")
    producer = ModelProducer.from_settings(settings)
    assert 0 < _MODEL_NUM_PREDICT <= 1024
    assert producer.adapter.num_predict == _MODEL_NUM_PREDICT
    opts = producer.adapter._request_options()
    assert opts["num_predict"] == _MODEL_NUM_PREDICT
    assert opts["temperature"] == 0 and opts["top_p"] == 1.0
    assert producer.adapter.keep_alive == "10m"
    chat = OllamaAdapter(settings)
    assert "num_predict" not in chat._request_options()
    assert chat.keep_alive == "30m"
    assert settings.model == "Qwen4-35B-A3B-abliterated"
