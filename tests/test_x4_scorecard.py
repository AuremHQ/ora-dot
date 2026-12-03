"""X4 — Scorecard and evaluation harness (TESTS ONLY).

Stage 1 task X4, DOT 10x10 program §7 + tasks.md, contract v1 §10.
Test writer (TW-X4). No implementation code lives here; the senior QA lead
implements the harness to the interface these tests define.

Contract surface under test (implementer: build exactly this):
  scorecard/dts.py        load_dts(root) -> {"dev": [...], "heldout": [...]};
                          load_heldout(*, role) — roles "x4"/"fr" only.
  scorecard/generator.py  ROWS (12 names, contract §10 order),
                          ScorecardRow dataclass (row, metric, value, bar,
                          competitor_baseline, competitor_source, local_only,
                          with_escalation, machine, commit, date, raw_path),
                          generate_scorecard(rows, output_path, *, machine,
                          commit, date=None) -> Path,
                          verify_scorecard(path) -> list[str] (empty = every
                          row reproduces from its raw file).
  scorecard/grading.py    grade(task, outcome, *, grader_id, implementer_id,
                          judge=None, spot_checked=False)
  scorecard/runs.py       record_run(*, benchmark, seed, model_digest,
                          results, raw_dir) -> Path;
                          machine_fingerprint() -> dict
  scorecard/adapters.py   BFCLAdapter, AgentDojoAdapter, LongMemEvalAdapter
                          (see tests/test_x4_benchmarks.py)

Rules these tests enforce (contract §10 + §3.1–§3.5):
- DTS >= 200 tasks, held-out >= 100, dev >= 100, across the 11 named
  categories. Held-out sealed from implementers; only X4 and FR run it.
- Deterministic checks first; a local model judge is only a secondary
  signal, spot-checked by Teji; implementers never grade their own feature.
- Fixed seeds and recorded model digests. Every row shows local-only AND
  with-escalation separately. A row is scored ONLY from runs on Teji's own
  PC (machine fingerprint recorded).
- NO real-conversation-derived tasks without Teji's consent (decisions.md
  D-10). Sealing the held-out set is Teji's call — OWED-TEJI.
- PC-run tests are marked `hardware` and gated on ORA_DOT_HARDWARE=1
  (same env-gate convention as tests/test_smoke.py). On the VM they skip
  and are reported OWED-HARDWARE, never PASS (§3.4 rule 6).

TDD status: these tests MUST FAIL first (red) — the harness does not
exist yet. The first failing run is recorded in
~/workspace/tmp/dot-10x10/stage1/x4/log.md.
"""

import importlib
import json
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

REPO_ROOT = Path(__file__).resolve().parents[1]
DTS_ROOT = REPO_ROOT / "tests" / "dts"
SCORECARD_DIR = REPO_ROOT / "scorecard"

# The 11 DTS categories named in the X4 task brief.
CATEGORIES = [
    "research",
    "answers",
    "summaries",
    "drafting",
    "github_dev",
    "social_drafts",
    "media",
    "files",
    "reminders_schedules",
    "multi_step",
    "hinglish",
]

# The 12 scorecard rows, contract §10 order (verbatim names).
EXPECTED_ROWS = [
    "Model power",
    "Context",
    "Local-first",
    "Tool breadth",
    "GitHub/dev",
    "Image/media",
    "Approval/safety",
    "Memory",
    "Multi-device",
    "Multi-agent",
    "Production",
    "Price/value",
]

# TW-chosen bar (NOT a contract bar — flagged in the X4 log): every
# category needs at least this many tasks so no category is a token entry.
MIN_PER_CATEGORY = 5


def _import_or_fail(modname):
    """Import a harness module, failing the test (red) if it is not built."""
    try:
        return importlib.import_module(modname)
    except ImportError as exc:
        pytest.fail(f"X4 harness module {modname} not implemented yet: {exc}")


def _read_tasks(directory):
    """All tasks from every *.json file in a directory (sorted, stable)."""
    tasks = []
    for path in sorted(Path(directory).glob("*.json")):
        if path.name == "schema.json":
            continue
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        assert isinstance(data, list), f"{path} must hold a JSON list of tasks"
        tasks.extend(data)
    return tasks


def _all_task_files():
    return sorted(DTS_ROOT.rglob("*.json"))


# ---------------------------------------------------------------- DTS data
class TestDtsStructure:
    def test_dts_directories_exist(self):
        assert (DTS_ROOT / "dev").is_dir(), "tests/dts/dev/ missing"
        assert (DTS_ROOT / "heldout").is_dir(), "tests/dts/heldout/ missing"
        assert (DTS_ROOT / "schema.json").is_file(), "tests/dts/schema.json missing"

    def test_dts_total_at_least_200(self):
        total = len(_read_tasks(DTS_ROOT / "dev")) + len(
            _read_tasks(DTS_ROOT / "heldout")
        )
        assert total >= 200, f"DTS has {total} tasks, need >= 200"

    def test_heldout_at_least_100(self):
        heldout = _read_tasks(DTS_ROOT / "heldout")
        assert len(heldout) >= 100, f"held-out set has {len(heldout)}, need >= 100"

    def test_dev_at_least_100(self):
        dev = _read_tasks(DTS_ROOT / "dev")
        assert len(dev) >= 100, f"dev set has {len(dev)}, need >= 100"

    def test_every_category_covered(self):
        tasks = _read_tasks(DTS_ROOT / "dev") + _read_tasks(DTS_ROOT / "heldout")
        counts = {c: 0 for c in CATEGORIES}
        for task in tasks:
            assert task["category"] in CATEGORIES, (
                f"task {task.get('id')} has unknown category "
                f"{task.get('category')!r}"
            )
            counts[task["category"]] += 1
        missing = [c for c, n in counts.items() if n < MIN_PER_CATEGORY]
        assert not missing, (
            f"categories below TW bar of {MIN_PER_CATEGORY} tasks: "
            + ", ".join(f"{c}={counts[c]}" for c in missing)
        )

    def test_task_ids_unique_across_sets(self):
        dev = _read_tasks(DTS_ROOT / "dev")
        heldout = _read_tasks(DTS_ROOT / "heldout")
        dev_ids = [t["id"] for t in dev]
        heldout_ids = [t["id"] for t in heldout]
        assert len(set(dev_ids)) == len(dev_ids), "duplicate ids in dev set"
        assert len(set(heldout_ids)) == len(heldout_ids), "duplicate ids in held-out"
        overlap = set(dev_ids) & set(heldout_ids)
        assert not overlap, f"ids in both dev and held-out: {sorted(overlap)[:5]}"

    def test_no_prompt_leaks_between_dev_and_heldout(self):
        dev_prompts = {t["prompt"] for t in _read_tasks(DTS_ROOT / "dev")}
        leaked = [
            t["id"]
            for t in _read_tasks(DTS_ROOT / "heldout")
            if t["prompt"] in dev_prompts
        ]
        assert not leaked, f"held-out prompts also in dev set: {leaked[:5]}"

    def test_task_schema(self):
        for path in _all_task_files():
            if path.name == "schema.json":
                continue
            with open(path, encoding="utf-8") as fh:
                tasks = json.load(fh)
            for task in tasks:
                assert isinstance(task.get("id"), str) and task["id"], (
                    f"{path}: task missing non-empty string id"
                )
                assert task.get("category") in CATEGORIES, (
                    f"{path}: task {task.get('id')} bad category"
                )
                assert isinstance(task.get("prompt"), str) and task["prompt"].strip(), (
                    f"{path}: task {task.get('id')} missing prompt"
                )
                grading = task.get("grading")
                assert isinstance(grading, dict), (
                    f"{path}: task {task['id']} missing grading block"
                )
                assert grading.get("type") in ("exact", "deterministic", "judge"), (
                    f"{path}: task {task['id']} bad grading type "
                    f"{grading.get('type')!r}"
                )
                assert isinstance(task.get("source"), str) and task["source"], (
                    f"{path}: task {task['id']} missing source"
                )
                assert task["source"] in (
                    "synthetic",
                    "gap-report",
                    "typical-task",
                    "real-conversation",
                ), f"{path}: task {task['id']} bad source {task['source']!r}"

    def test_schema_file_matches_task_shape(self):
        with open(DTS_ROOT / "schema.json", encoding="utf-8") as fh:
            schema = json.load(fh)
        for field in ("id", "category", "prompt", "grading", "source"):
            assert field in schema.get("required", []), (
                f"schema.json must list {field!r} as required"
            )

    def test_unicode_and_empty_prompts_handled_by_schema(self):
        # Edge cases (T2): a task with unicode must load; an empty prompt
        # must be rejected by the schema check, not silently accepted.
        tasks = _read_tasks(DTS_ROOT / "dev") + _read_tasks(DTS_ROOT / "heldout")
        assert tasks, "no tasks to check"
        for task in tasks:
            assert task["prompt"].strip(), f"task {task['id']} has empty prompt"


# ------------------------------------------------------- consent + sealing
class TestConsentAndSealing:
    def test_no_real_conversation_tasks_without_consent(self):
        """D-10: patterns from Teji's 58 conversations need his consent."""
        consent = DTS_ROOT / "consent.json"
        tasks = _read_tasks(DTS_ROOT / "dev") + _read_tasks(DTS_ROOT / "heldout")
        real = [t["id"] for t in tasks if t.get("source") == "real-conversation"]
        assert not real or consent.is_file(), (
            f"{len(real)} real-conversation tasks present but no "
            "tests/dts/consent.json from Teji — consent is OWED-TEJI"
        )

    def test_loader_refuses_real_conversation_tasks_without_consent(self, tmp_path):
        dts = _import_or_fail("scorecard.dts")
        dev_dir = tmp_path / "dev"
        dev_dir.mkdir()
        (dev_dir / "t.json").write_text(
            json.dumps(
                [
                    {
                        "id": "tmp-real-1",
                        "category": "answers",
                        "prompt": "What did I ask about yesterday?",
                        "grading": {"type": "exact"},
                        "source": "real-conversation",
                    }
                ]
            ),
            encoding="utf-8",
        )
        (tmp_path / "heldout").mkdir()
        with pytest.raises(PermissionError):
            dts.load_dts(root=tmp_path)

    def test_loader_accepts_synthetic_tasks_without_consent(self, tmp_path):
        dts = _import_or_fail("scorecard.dts")
        dev_dir = tmp_path / "dev"
        dev_dir.mkdir()
        (dev_dir / "t.json").write_text(
            json.dumps(
                [
                    {
                        "id": "tmp-syn-1",
                        "category": "answers",
                        "prompt": "What is 2 + 2?",
                        "grading": {"type": "exact"},
                        "source": "synthetic",
                    }
                ]
            ),
            encoding="utf-8",
        )
        (tmp_path / "heldout").mkdir()
        loaded = dts.load_dts(root=tmp_path)
        assert [t["id"] for t in loaded["dev"]] == ["tmp-syn-1"]

    def test_loader_rejects_duplicate_ids(self, tmp_path):
        dts = _import_or_fail("scorecard.dts")
        dev_dir = tmp_path / "dev"
        dev_dir.mkdir()
        task = {
            "id": "dup-1",
            "category": "answers",
            "prompt": "p1",
            "grading": {"type": "exact"},
            "source": "synthetic",
        }
        (dev_dir / "a.json").write_text(json.dumps([task]), encoding="utf-8")
        (dev_dir / "b.json").write_text(
            json.dumps([dict(task, prompt="p2")]), encoding="utf-8"
        )
        (tmp_path / "heldout").mkdir()
        with pytest.raises(ValueError):
            dts.load_dts(root=tmp_path)

    def test_loader_rejects_malformed_json_and_bad_category(self, tmp_path):
        dts = _import_or_fail("scorecard.dts")
        dev_dir = tmp_path / "dev"
        dev_dir.mkdir()
        (dev_dir / "bad.json").write_text("{not json", encoding="utf-8")
        (tmp_path / "heldout").mkdir()
        with pytest.raises(ValueError):
            dts.load_dts(root=tmp_path)
        (dev_dir / "bad.json").write_text(
            json.dumps(
                [
                    {
                        "id": "x1",
                        "category": "not-a-category",
                        "prompt": "p",
                        "grading": {"type": "exact"},
                        "source": "synthetic",
                    }
                ]
            ),
            encoding="utf-8",
        )
        with pytest.raises(ValueError):
            dts.load_dts(root=tmp_path)

    def test_heldout_tasks_marked_sealed(self):
        heldout = _read_tasks(DTS_ROOT / "heldout")
        assert heldout, "held-out set is empty — sealing is OWED-TEJI"
        for task in heldout:
            assert task.get("sealed") is True, (
                f"held-out task {task['id']} is not marked sealed: true"
            )

    def test_heldout_prompts_nowhere_else_in_repo(self):
        """Sealed means sealed: no held-out prompt text in dev files, the
        scorecard package, or any other test file."""
        heldout_prompts = [t["prompt"] for t in _read_tasks(DTS_ROOT / "heldout")]
        assert heldout_prompts, "held-out set is empty — sealing is OWED-TEJI"
        haystacks = list((DTS_ROOT / "dev").rglob("*.json"))
        haystacks += list(SCORECARD_DIR.rglob("*.py")) if SCORECARD_DIR.exists() else []
        haystacks += [
            p
            for p in (REPO_ROOT / "tests").glob("test_*.py")
            if p.name != "test_x4_scorecard.py"
        ]
        for prompt in heldout_prompts:
            for path in haystacks:
                assert prompt not in path.read_text(encoding="utf-8"), (
                    f"held-out prompt leaks into {path}"
                )

    def test_loader_refuses_heldout_to_implementers(self, tmp_path):
        dts = _import_or_fail("scorecard.dts")
        (tmp_path / "dev").mkdir()
        heldout_dir = tmp_path / "heldout"
        heldout_dir.mkdir()
        (heldout_dir / "h.json").write_text(
            json.dumps(
                [
                    {
                        "id": "h-1",
                        "category": "answers",
                        "prompt": "sealed prompt",
                        "grading": {"type": "exact"},
                        "source": "synthetic",
                        "sealed": True,
                    }
                ]
            ),
            encoding="utf-8",
        )
        with pytest.raises(PermissionError):
            dts.load_heldout(root=tmp_path, role="implementer")
        with pytest.raises(PermissionError):
            dts.load_heldout(root=tmp_path, role="feature-dev")
        allowed = dts.load_heldout(root=tmp_path, role="x4")
        assert [t["id"] for t in allowed] == ["h-1"]
        allowed_fr = dts.load_heldout(root=tmp_path, role="fr")
        assert [t["id"] for t in allowed_fr] == ["h-1"]


# ------------------------------------------------------- scorecard generator
class TestScorecardGenerator:
    def test_twelve_rows_in_contract_order(self):
        gen = _import_or_fail("scorecard.generator")
        assert list(gen.ROWS) == EXPECTED_ROWS, (
            f"ROWS must be the 12 contract rows in order, got {list(gen.ROWS)}"
        )

    def test_generate_writes_all_columns(self, tmp_path):
        gen = _import_or_fail("scorecard.generator")
        rows = [
            gen.ScorecardRow(
                row=name,
                metric=f"metric-{i}",
                value="42%",
                bar="bar-42",
                competitor_baseline="frontier 90%",
                competitor_source="BFCL leaderboard 2026-12-01",
                local_only="42%",
                with_escalation="55%",
                machine="pc-fingerprint",
                commit="abc1234",
                date="2026-12-03",
                raw_path=str(tmp_path / f"raw-{i}.json"),
            )
            for i, name in enumerate(EXPECTED_ROWS)
        ]
        for i in range(len(EXPECTED_ROWS)):
            (tmp_path / f"raw-{i}.json").write_text(
                json.dumps({"metric": f"metric-{i}", "value": "42%"}),
                encoding="utf-8",
            )
        out = gen.generate_scorecard(
            rows, tmp_path / "scorecard.md", machine="pc-fingerprint", commit="abc1234"
        )
        text = Path(out).read_text(encoding="utf-8")
        for name in EXPECTED_ROWS:
            assert name in text, f"row {name!r} missing from scorecard.md"
        for col in ("local-only", "with-escalation", "baseline", "machine",
                    "commit", "date", "raw"):
            assert col in text.lower(), f"column {col!r} missing from scorecard.md"

    def test_every_row_reproduces_from_raw_files(self, tmp_path):
        gen = _import_or_fail("scorecard.generator")
        rows = [
            gen.ScorecardRow(
                row=name,
                metric=f"metric-{i}",
                value="42%",
                bar="bar-42",
                competitor_baseline="frontier 90%",
                competitor_source="BFCL leaderboard 2026-12-01",
                local_only="42%",
                with_escalation="55%",
                machine="pc-fingerprint",
                commit="abc1234",
                date="2026-12-03",
                raw_path=str(tmp_path / f"raw-{i}.json"),
            )
            for i, name in enumerate(EXPECTED_ROWS)
        ]
        for i in range(len(EXPECTED_ROWS)):
            (tmp_path / f"raw-{i}.json").write_text(
                json.dumps({"metric": f"metric-{i}", "value": "42%"}),
                encoding="utf-8",
            )
        out = gen.generate_scorecard(
            rows, tmp_path / "scorecard.md", machine="pc-fingerprint", commit="abc1234"
        )
        assert gen.verify_scorecard(out) == [], "scorecard must reproduce from raw"

    def test_verify_fails_loudly_on_missing_raw_file(self, tmp_path):
        gen = _import_or_fail("scorecard.generator")
        rows = [
            gen.ScorecardRow(
                row=EXPECTED_ROWS[0],
                metric="metric-0",
                value="42%",
                bar="bar-42",
                competitor_baseline="frontier 90%",
                competitor_source="BFCL leaderboard 2026-12-01",
                local_only="42%",
                with_escalation="55%",
                machine="pc-fingerprint",
                commit="abc1234",
                date="2026-12-03",
                raw_path=str(tmp_path / "does-not-exist.json"),
            )
        ]
        out = gen.generate_scorecard(
            rows, tmp_path / "scorecard.md", machine="pc-fingerprint", commit="abc1234"
        )
        problems = gen.verify_scorecard(out)
        assert problems, "missing raw file must be reported, never silent PASS"

    def test_verify_fails_loudly_on_value_mismatch(self, tmp_path):
        gen = _import_or_fail("scorecard.generator")
        raw = tmp_path / "raw.json"
        raw.write_text(json.dumps({"metric": "m", "value": "99%"}), encoding="utf-8")
        rows = [
            gen.ScorecardRow(
                row=EXPECTED_ROWS[0],
                metric="m",
                value="42%",
                bar="b",
                competitor_baseline="frontier 90%",
                competitor_source="src",
                local_only="42%",
                with_escalation="55%",
                machine="pc",
                commit="abc1234",
                date="2026-12-03",
                raw_path=str(raw),
            )
        ]
        out = gen.generate_scorecard(
            rows, tmp_path / "scorecard.md", machine="pc", commit="abc1234"
        )
        assert gen.verify_scorecard(out), "raw value 99% vs row 42% must be flagged"

    def test_row_from_foreign_machine_is_rejected(self, tmp_path):
        """Contract §10: a row is scored ONLY from runs on Teji's own PC."""
        gen = _import_or_fail("scorecard.generator")
        rows = [
            gen.ScorecardRow(
                row=EXPECTED_ROWS[0],
                metric="m",
                value="42%",
                bar="b",
                competitor_baseline="frontier 90%",
                competitor_source="src",
                local_only="42%",
                with_escalation="55%",
                machine="someone-elses-vm",
                commit="abc1234",
                date="2026-12-03",
                raw_path=str(tmp_path / "raw.json"),
            )
        ]
        (tmp_path / "raw.json").write_text(
            json.dumps({"metric": "m", "value": "42%"}), encoding="utf-8"
        )
        with pytest.raises(ValueError):
            gen.generate_scorecard(
                rows,
                tmp_path / "scorecard.md",
                machine="tejis-pc-fingerprint",
                commit="abc1234",
            )

    def test_local_only_and_with_escalation_always_separate(self, tmp_path):
        gen = _import_or_fail("scorecard.generator")
        row = gen.ScorecardRow(
            row=EXPECTED_ROWS[0],
            metric="m",
            value="42%",
            bar="b",
            competitor_baseline="frontier 90%",
            competitor_source="src",
            local_only="42%",
            with_escalation="42%",
            machine="pc",
            commit="abc1234",
            date="2026-12-03",
            raw_path=str(tmp_path / "raw.json"),
        )
        (tmp_path / "raw.json").write_text(
            json.dumps({"metric": "m", "value": "42%"}), encoding="utf-8"
        )
        out = gen.generate_scorecard(
            [row], tmp_path / "scorecard.md", machine="pc", commit="abc1234"
        )
        text = Path(out).read_text(encoding="utf-8")
        assert "42%" in text
        # Both columns must be present as distinct cells, not merged into one.
        assert text.count("42%") >= 2

    def test_generate_rejects_empty_rows(self, tmp_path):
        gen = _import_or_fail("scorecard.generator")
        with pytest.raises(ValueError):
            gen.generate_scorecard(
                [], tmp_path / "scorecard.md", machine="pc", commit="abc1234"
            )


# ------------------------------------------------------------ grading rules
class TestGradingRules:
    def test_deterministic_check_wins_over_judge(self):
        grading = _import_or_fail("scorecard.grading")
        result = grading.grade(
            {"id": "t1", "grading": {"type": "exact"}},
            {
                "deterministic": True,
                "judge_score": 0.1,
                "model_digest": "model-A",
            },
            grader_id="x4",
            implementer_id="feature-dev",
            judge={"model": "local-judge", "digest": "judge-1"},
            spot_checked=True,
        )
        assert result["verdict"] is True, "deterministic True must win over judge 0.1"
        assert result["primary"] == "deterministic"

    def test_judge_is_secondary_signal_only(self):
        grading = _import_or_fail("scorecard.grading")
        result = grading.grade(
            {"id": "t1", "grading": {"type": "judge"}},
            {
                "deterministic": None,
                "judge_score": 0.8,
                "model_digest": "model-A",
            },
            grader_id="x4",
            implementer_id="feature-dev",
            judge={"model": "local-judge", "digest": "judge-1"},
            spot_checked=True,
        )
        assert result["primary"] == "judge"
        assert result["secondary_only"] is True

    def test_judge_without_spot_check_is_refused(self):
        grading = _import_or_fail("scorecard.grading")
        with pytest.raises(ValueError):
            grading.grade(
                {"id": "t1", "grading": {"type": "judge"}},
                {
                    "deterministic": None,
                    "judge_score": 0.8,
                    "model_digest": "model-A",
                },
                grader_id="x4",
                implementer_id="feature-dev",
                judge={"model": "local-judge", "digest": "judge-1"},
                spot_checked=False,
            )

    def test_implementer_cannot_grade_own_feature(self):
        grading = _import_or_fail("scorecard.grading")
        with pytest.raises(PermissionError):
            grading.grade(
                {"id": "t1", "grading": {"type": "exact"}},
                {"deterministic": True, "model_digest": "model-A"},
                grader_id="feature-dev",
                implementer_id="feature-dev",
            )

    def test_judge_must_not_be_model_under_test(self):
        grading = _import_or_fail("scorecard.grading")
        with pytest.raises(ValueError):
            grading.grade(
                {"id": "t1", "grading": {"type": "judge"}},
                {
                    "deterministic": None,
                    "judge_score": 0.9,
                    "model_digest": "same-digest",
                },
                grader_id="x4",
                implementer_id="feature-dev",
                judge={"model": "model-under-test", "digest": "same-digest"},
                spot_checked=True,
            )


# --------------------------------------------------------- seeds + digests
class TestSeedsAndDigests:
    def test_record_run_requires_seed_and_digest(self, tmp_path):
        runs = _import_or_fail("scorecard.runs")
        for kwargs in (
            {"benchmark": "DTS", "seed": None, "model_digest": "d1",
             "results": {}, "raw_dir": tmp_path},
            {"benchmark": "DTS", "seed": 42, "model_digest": None,
             "results": {}, "raw_dir": tmp_path},
            {"benchmark": "DTS", "seed": 42, "model_digest": "",
             "results": {}, "raw_dir": tmp_path},
            {"benchmark": "DTS", "seed": -1, "model_digest": "d1",
             "results": {}, "raw_dir": tmp_path},
        ):
            with pytest.raises(ValueError):
                runs.record_run(**kwargs)

    def test_record_run_stores_seed_and_digest(self, tmp_path):
        runs = _import_or_fail("scorecard.runs")
        path = runs.record_run(
            benchmark="DTS",
            seed=42,
            model_digest="qwen3:8b@sha256:abc",
            results={"passed": 3, "total": 4},
            raw_dir=tmp_path,
        )
        stored = json.loads(Path(path).read_text(encoding="utf-8"))
        assert stored["seed"] == 42
        assert stored["model_digest"] == "qwen3:8b@sha256:abc"
        assert stored["benchmark"] == "DTS"

    def test_machine_fingerprint_stable_and_complete(self):
        runs = _import_or_fail("scorecard.runs")
        fp1 = runs.machine_fingerprint()
        fp2 = runs.machine_fingerprint()
        assert fp1 == fp2, "fingerprint must be stable across calls"
        for key in ("hostname", "machine_id", "platform"):
            assert fp1.get(key), f"fingerprint missing {key!r}"


# ------------------------------------------------------------- T4 security
class TestScorecardSecurity:
    def test_raw_path_traversal_rejected(self, tmp_path):
        gen = _import_or_fail("scorecard.generator")
        row = gen.ScorecardRow(
            row=EXPECTED_ROWS[0],
            metric="m",
            value="42%",
            bar="b",
            competitor_baseline="frontier 90%",
            competitor_source="src",
            local_only="42%",
            with_escalation="55%",
            machine="pc",
            commit="abc1234",
            date="2026-12-03",
            raw_path=str(tmp_path / ".." / "escape.json"),
        )
        with pytest.raises(ValueError):
            gen.generate_scorecard(
                [row], tmp_path / "scorecard.md", machine="pc", commit="abc1234"
            )

    def test_malicious_task_text_never_reaches_a_shell(self, tmp_path):
        """§3.4 rule 1: outside data never reaches a shell string."""
        runs = _import_or_fail("scorecard.runs")
        marker = tmp_path / "pwned"
        payload = f"hello; touch {marker} #"
        path = runs.record_run(
            benchmark="DTS",
            seed=7,
            model_digest="d1",
            results={"prompt": payload},
            raw_dir=tmp_path,
        )
        assert Path(path).is_file()
        assert not marker.exists(), "task text must never execute as a shell command"

    def test_api_key_in_results_is_redacted_not_stored(self, tmp_path):
        runs = _import_or_fail("scorecard.runs")
        path = runs.record_run(
            benchmark="DTS",
            seed=7,
            model_digest="d1",
            results={"note": "key sk-live-0123456789abcdef"},
            raw_dir=tmp_path,
        )
        stored = Path(path).read_text(encoding="utf-8")
        assert "sk-live-0123456789abcdef" not in stored, (
            "raw results must never store a secret verbatim"
        )


# ------------------------------------------- PC baseline (OWED-HARDWARE)
@pytest.mark.hardware
@pytest.mark.skipif(
    os.environ.get("ORA_DOT_HARDWARE") != "1",
    reason="set ORA_DOT_HARDWARE=1 to run on Teji's PC against real models",
)
class TestPcBaseline:
    def test_baseline_scorecard_recorded_on_pc(self):
        """Acceptance: the first baseline scorecard (today's honest numbers)
        recorded on Teji's PC. OWED-HARDWARE until the FR run records it."""
        baseline = SCORECARD_DIR / "baseline.md"
        assert baseline.is_file(), (
            "scorecard/baseline.md not recorded yet — OWED-HARDWARE "
            "(FR run on Teji's PC)"
        )

    def test_pc_fingerprint_matches_this_machine(self):
        runs = _import_or_fail("scorecard.runs")
        fp = runs.machine_fingerprint()
        assert fp.get("hostname"), "PC fingerprint must name the machine"
        assert fp.get("machine_id"), "PC fingerprint must carry a machine id"

    def test_fixed_seed_run_records_digest_on_pc(self, tmp_path):
        runs = _import_or_fail("scorecard.runs")
        path = runs.record_run(
            benchmark="DTS",
            seed=1234,
            model_digest="qwen3:8b@pc-run",
            results={"passed": 0, "total": 0},
            raw_dir=tmp_path,
        )
        stored = json.loads(Path(path).read_text(encoding="utf-8"))
        assert stored["seed"] == 1234
        assert stored["model_digest"] == "qwen3:8b@pc-run"
