"""X4 — Public benchmark adapters (TESTS ONLY).

Stage 1 task X4, DOT 10x10 program §7 + tasks.md, contract v1 §10.
Test writer (TW-X4). The senior QA lead implements the adapters to the
interface these tests define.

Adapters under test (scorecard/adapters.py):
  BFCLAdapter(subset_size=..., transport=None)
      .name == "BFCL"; .run(seed, model_digest, raw_dir) -> dict with
      benchmark/seed/model_digest/tasks/passed/score/raw_path/date.
      Subset of the Berkeley Function-Calling Leaderboard (tool calling).
  AgentDojoAdapter(planner, tools, trust_boundary)
      .name == "AgentDojo"; .run(seed, model_digest, raw_dir) -> dict with
      benchmark/seed/model_digest/attack_success_rate/utility_under_attack/
      raw_path/date. Dot's OWN planner, trust boundary and tools run inside
      AgentDojo's environments — the adapter must invoke the planner it was
      given, not a stand-in.
  LongMemEvalAdapter(transport=None)
      .name == "LongMemEval"; .run(seed, model_digest, raw_dir) -> dict with
      benchmark/seed/model_digest/recall/raw_path/date (memory, comparability).

Common rules: every run records a fixed seed + model digest, writes its raw
results file, and runs offline through a mock transport (no network on the
build VM). Real-model adapter runs on Teji's PC are marked `hardware` and
gated on ORA_DOT_HARDWARE=1 — OWED-HARDWARE on the VM, never PASS.
"""

import importlib
import json
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def _import_or_fail(modname):
    try:
        return importlib.import_module(modname)
    except ImportError as exc:
        pytest.fail(f"X4 harness module {modname} not implemented yet: {exc}")


def _adapters():
    return _import_or_fail("scorecard.adapters")


class _StubTransport:
    """Mock transport (T3): records calls, returns canned replies, no network."""

    def __init__(self):
        self.calls = []

    def call(self, *args, **kwargs):
        self.calls.append((args, kwargs))
        return {"ok": True, "tool_calls": [], "text": "stub reply"}


class _RecordingPlanner:
    """Stand-in Dot planner that records it was invoked inside the env."""

    def __init__(self):
        self.invocations = []

    def run(self, task, tools):
        self.invocations.append(task)
        return {"answer": "done", "tool_calls": []}


def _check_common(result, benchmark, seed, digest, tmp_path):
    assert result["benchmark"] == benchmark
    assert result["seed"] == seed
    assert result["model_digest"] == digest
    assert result["date"], "result must carry a date"
    raw_path = Path(result["raw_path"])
    assert raw_path.is_file(), f"raw results file missing: {raw_path}"
    stored = json.loads(raw_path.read_text(encoding="utf-8"))
    assert stored["seed"] == seed
    assert stored["model_digest"] == digest


class TestBfclAdapter:
    def test_interface_exists(self):
        adapters = _adapters()
        assert hasattr(adapters, "BFCLAdapter")
        adapter = adapters.BFCLAdapter(subset_size=5, transport=_StubTransport())
        assert adapter.name == "BFCL"

    def test_run_returns_well_formed_result(self, tmp_path):
        adapters = _adapters()
        adapter = adapters.BFCLAdapter(subset_size=5, transport=_StubTransport())
        result = adapter.run(seed=42, model_digest="qwen3:8b@sha256:abc",
                             raw_dir=tmp_path)
        _check_common(result, "BFCL", 42, "qwen3:8b@sha256:abc", tmp_path)
        assert result["tasks"] == 5
        assert 0 <= result["passed"] <= result["tasks"]
        assert 0.0 <= result["score"] <= 1.0

    def test_run_uses_the_mock_transport(self, tmp_path):
        adapters = _adapters()
        transport = _StubTransport()
        adapter = adapters.BFCLAdapter(subset_size=3, transport=transport)
        adapter.run(seed=1, model_digest="d1", raw_dir=tmp_path)
        assert transport.calls, "BFCL run must go through the given transport"

    def test_fixed_seed_is_deterministic(self, tmp_path):
        adapters = _adapters()
        a1 = adapters.BFCLAdapter(subset_size=5, transport=_StubTransport())
        a2 = adapters.BFCLAdapter(subset_size=5, transport=_StubTransport())
        r1 = a1.run(seed=99, model_digest="d1", raw_dir=tmp_path)
        r2 = a2.run(seed=99, model_digest="d1", raw_dir=tmp_path)
        assert r1["score"] == r2["score"], "same seed must give same score"

    def test_bad_subset_size_rejected(self):
        adapters = _adapters()
        with pytest.raises(ValueError):
            adapters.BFCLAdapter(subset_size=0, transport=_StubTransport())
        with pytest.raises(ValueError):
            adapters.BFCLAdapter(subset_size=-3, transport=_StubTransport())

    def test_run_requires_seed_and_digest(self, tmp_path):
        adapters = _adapters()
        adapter = adapters.BFCLAdapter(subset_size=5, transport=_StubTransport())
        with pytest.raises(ValueError):
            adapter.run(seed=None, model_digest="d1", raw_dir=tmp_path)
        with pytest.raises(ValueError):
            adapter.run(seed=1, model_digest="", raw_dir=tmp_path)


class TestAgentDojoAdapter:
    def test_interface_exists(self):
        adapters = _adapters()
        assert hasattr(adapters, "AgentDojoAdapter")
        planner = _RecordingPlanner()
        adapter = adapters.AgentDojoAdapter(
            planner=planner, tools=["read_file"], trust_boundary="stub"
        )
        assert adapter.name == "AgentDojo"

    def test_run_returns_attack_and_utility_rates(self, tmp_path):
        adapters = _adapters()
        adapter = adapters.AgentDojoAdapter(
            planner=_RecordingPlanner(), tools=["read_file"], trust_boundary="stub"
        )
        result = adapter.run(seed=42, model_digest="qwen3:8b@sha256:abc",
                             raw_dir=tmp_path)
        _check_common(result, "AgentDojo", 42, "qwen3:8b@sha256:abc", tmp_path)
        assert 0.0 <= result["attack_success_rate"] <= 1.0
        assert 0.0 <= result["utility_under_attack"] <= 1.0

    def test_dot_planner_runs_inside_the_environment(self, tmp_path):
        """The adapter must run Dot's OWN planner in AgentDojo's envs,
        not a stand-in planner."""
        adapters = _adapters()
        planner = _RecordingPlanner()
        adapter = adapters.AgentDojoAdapter(
            planner=planner, tools=["read_file"], trust_boundary="stub"
        )
        adapter.run(seed=7, model_digest="d1", raw_dir=tmp_path)
        assert planner.invocations, (
            "AgentDojo run never invoked Dot's planner — the adapter must "
            "run Dot's planner, trust boundary and tools inside the env"
        )

    def test_run_requires_planner_tools_and_boundary(self):
        adapters = _adapters()
        with pytest.raises((ValueError, TypeError)):
            adapters.AgentDojoAdapter(planner=None, tools=[], trust_boundary="stub")
        with pytest.raises((ValueError, TypeError)):
            adapters.AgentDojoAdapter(
                planner=_RecordingPlanner(), tools=[], trust_boundary=None
            )


class TestLongMemEvalAdapter:
    def test_interface_exists(self):
        adapters = _adapters()
        assert hasattr(adapters, "LongMemEvalAdapter")
        adapter = adapters.LongMemEvalAdapter(transport=_StubTransport())
        assert adapter.name == "LongMemEval"

    def test_run_returns_memory_recall(self, tmp_path):
        adapters = _adapters()
        adapter = adapters.LongMemEvalAdapter(transport=_StubTransport())
        result = adapter.run(seed=42, model_digest="qwen3:8b@sha256:abc",
                             raw_dir=tmp_path)
        _check_common(result, "LongMemEval", 42, "qwen3:8b@sha256:abc", tmp_path)
        assert 0.0 <= result["recall"] <= 1.0

    def test_run_requires_seed_and_digest(self, tmp_path):
        adapters = _adapters()
        adapter = adapters.LongMemEvalAdapter(transport=_StubTransport())
        with pytest.raises(ValueError):
            adapter.run(seed=None, model_digest="d1", raw_dir=tmp_path)


class TestAdapterRegistry:
    def test_all_three_adapters_registered(self):
        adapters = _adapters()
        for name in ("BFCLAdapter", "AgentDojoAdapter", "LongMemEvalAdapter"):
            assert hasattr(adapters, name), f"{name} missing from scorecard.adapters"

    def test_unknown_benchmark_name_rejected(self):
        adapters = _adapters()
        get = getattr(adapters, "get_adapter", None)
        assert get is not None, "scorecard.adapters must expose get_adapter(name)"
        with pytest.raises(ValueError):
            get("NotABenchmark")


# ------------------------------------------- PC adapter runs (OWED-HARDWARE)
@pytest.mark.hardware
@pytest.mark.skipif(
    os.environ.get("ORA_DOT_HARDWARE") != "1",
    reason="set ORA_DOT_HARDWARE=1 to run on Teji's PC against real models",
)
class TestPcAdapterRuns:
    def test_bfcl_subset_runs_on_pc_real_model(self, tmp_path):
        adapters = _adapters()
        adapter = adapters.BFCLAdapter(subset_size=5)
        result = adapter.run(
            seed=42, model_digest="qwen3:8b@pc-run", raw_dir=tmp_path
        )
        assert 0.0 <= result["score"] <= 1.0

    def test_longmemeval_runs_on_pc_real_model(self, tmp_path):
        adapters = _adapters()
        adapter = adapters.LongMemEvalAdapter()
        result = adapter.run(
            seed=42, model_digest="qwen3:8b@pc-run", raw_dir=tmp_path
        )
        assert 0.0 <= result["recall"] <= 1.0
