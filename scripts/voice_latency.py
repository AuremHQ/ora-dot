#!/usr/bin/env python3
"""Jarvis v4 P0 voice latency + accuracy harness (stdlib only, no downloads).

Every number a later phase claims comes from here or is labelled an
estimate. Each latency step is measured 10 times; the report carries
median AND p95 — one good run never proves a target.

Targets (Jarvis v4 blueprint section 2, Teji GO 2026-12-18):
  wake phrase end -> chime          <= 400 ms
  speech end -> transcript ready    <= 1.2 s
  transcript -> first token         <= 1.5 s
  first token -> first audio        <= 0.8 s
  speech end -> reply starts        <= 3.5 s (end to end)
  "Hey Dot, kya time hua" -> reply  <  1.5 s
  repeat command (cache hit)        <= 2.0 s
  barge-in stop                     <  150 ms, 10/10 runs
Accuracy targets: WER <= 15%, command-intent accuracy >= 90%.

Usage:
  python scripts/voice_latency.py --self-test
      Proves the maths on synthetic samples (labelled synthetic).
  python scripts/voice_latency.py --samples run.json
      run.json: {"wake_to_chime_ms": [..10 numbers..], ...}
      Missing steps are reported as NOT MEASURED, never guessed.
  python scripts/voice_latency.py --score-transcripts pairs.json
      pairs.json: [{"id": "H01", "reference": "...", "hypothesis": "...",
                    "expected_intent": "open_app", "heard_intent": "open_app"}]
      Prints WER + intent accuracy against the fixture register.
  python scripts/voice_latency.py --check-fixtures
      Validates tests/voice_fixtures/*.json counts and shape.
"""
from __future__ import annotations

import argparse
import json
import math
import statistics
import sys
from pathlib import Path

RUNS_REQUIRED = 10

# step -> (target_ms, strict_less_than)
TARGETS_MS = {
    "wake_to_chime": (400, False),
    "speech_end_to_transcript": (1200, False),
    "transcript_to_first_token": (1500, False),
    "first_token_to_first_audio": (800, False),
    "speech_end_to_reply": (3500, False),
    "time_query_reply": (1500, True),
    "repeat_command_reply": (2000, False),
    "barge_in_stop": (150, True),
}
WER_TARGET = 0.15
INTENT_TARGET = 0.90

FIXTURE_DIR = Path(__file__).resolve().parent.parent / "tests" / "voice_fixtures"


def percentile(values, pct):
    """Nearest-rank percentile; honest for n=10 (p95 = worst run)."""
    if not values:
        raise ValueError("percentile of empty sample set")
    ordered = sorted(values)
    rank = max(1, math.ceil(pct / 100.0 * len(ordered)))
    return ordered[rank - 1]


def summarise_step(name, samples_ms):
    target, strict = TARGETS_MS[name]
    if not samples_ms:
        return {"step": name, "status": "NOT MEASURED", "target_ms": target}
    median = statistics.median(samples_ms)
    p95 = percentile(samples_ms, 95)
    ok = (lambda v: v < target) if strict else (lambda v: v <= target)
    return {
        "step": name,
        "runs": len(samples_ms),
        "runs_required": RUNS_REQUIRED,
        "median_ms": round(median, 1),
        "p95_ms": round(p95, 1),
        "target_ms": target,
        "strict_less_than": strict,
        # A target counts as met only with the full 10 runs and p95 inside.
        "status": "PASS" if len(samples_ms) >= RUNS_REQUIRED and ok(p95) else "MISS",
    }


def latency_report(samples):
    return [summarise_step(name, samples.get(name, [])) for name in TARGETS_MS]


def _edit_distance(a, b):
    row = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        prev, row[0] = row[0], i
        for j, y in enumerate(b, 1):
            cur = row[j]
            row[j] = min(row[j] + 1, row[j - 1] + 1, prev + (x != y))
            prev = cur
    return row[-1]


def normalise(text):
    return "".join(c for c in text.lower() if c.isalnum() or c.isspace()).split()


def wer(reference, hypothesis):
    ref, hyp = normalise(reference), normalise(hypothesis)
    if not ref:
        return 0.0 if not hyp else 1.0
    return _edit_distance(ref, hyp) / len(ref)


def accuracy_report(pairs):
    if not pairs:
        return {"status": "NOT MEASURED"}
    total_ref = sum(len(normalise(p["reference"])) for p in pairs)
    total_err = sum(
        _edit_distance(normalise(p["reference"]), normalise(p["hypothesis"]))
        for p in pairs
    )
    corpus_wer = total_err / total_ref if total_ref else 1.0
    intent_pairs = [p for p in pairs if p.get("expected_intent")]
    intent_ok = sum(
        1 for p in intent_pairs if p.get("heard_intent") == p["expected_intent"]
    )
    intent_acc = intent_ok / len(intent_pairs) if intent_pairs else None
    return {
        "lines": len(pairs),
        "wer": round(corpus_wer, 4),
        "wer_target": WER_TARGET,
        "wer_status": "PASS" if corpus_wer <= WER_TARGET else "MISS",
        "intent_lines": len(intent_pairs),
        "intent_accuracy": round(intent_acc, 4) if intent_acc is not None else None,
        "intent_target": INTENT_TARGET,
        "intent_status": (
            "PASS" if intent_acc is not None and intent_acc >= INTENT_TARGET else "MISS"
        ),
    }


def check_fixtures(fixture_dir=FIXTURE_DIR):
    problems = []
    hinglish = json.loads((fixture_dir / "hinglish_phrases.json").read_text("utf-8"))
    if len(hinglish) != 50:
        problems.append(f"hinglish_phrases: {len(hinglish)} lines, need 50")
    cats = {}
    for line in hinglish:
        cats[line["category"]] = cats.get(line["category"], 0) + 1
    intents = json.loads((fixture_dir / "intent_fixtures.json").read_text("utf-8"))
    if len(intents) != 20:
        problems.append(f"intent_fixtures: {len(intents)} commands, need 20")
    for item in intents:
        if not item.get("expected_action") or not item.get("gate_class"):
            problems.append(f"intent {item.get('id')}: missing action/gate_class")
    noise = json.loads((fixture_dir / "noise_fixtures.json").read_text("utf-8"))
    if len(noise) < 6:
        problems.append(f"noise_fixtures: {len(noise)} entries, need >= 6")
    e2e = json.loads((fixture_dir / "e2e_register.json").read_text("utf-8"))
    if not e2e:
        problems.append("e2e_register: empty")
    return {
        "hinglish_lines": len(hinglish),
        "hinglish_categories": cats,
        "intent_commands": len(intents),
        "noise_fixtures": len(noise),
        "e2e_fixtures": len(e2e),
        "problems": problems,
        "status": "PASS" if not problems else "MISS",
    }


def self_test():
    samples = {name: [target * 0.5] * RUNS_REQUIRED
               for name, (target, _s) in TARGETS_MS.items()}
    report = latency_report(samples)
    assert all(r["status"] == "PASS" for r in report), report
    slow = dict(samples, wake_to_chime=[999] * RUNS_REQUIRED)
    assert summarise_step("wake_to_chime", slow["wake_to_chime"])["status"] == "MISS"
    assert summarise_step("wake_to_chime", [])["status"] == "NOT MEASURED"
    assert wer("chrome kholo", "chrome kholo") == 0.0
    assert abs(wer("chrome kholo abhi", "chrome kholo") - 1 / 3) < 1e-9
    acc = accuracy_report([{"reference": "kya time hua", "hypothesis": "kya time hua",
                             "expected_intent": "time_query",
                             "heard_intent": "time_query"}])
    assert acc["wer_status"] == "PASS" and acc["intent_status"] == "PASS", acc
    return {"self_test": "PASS (synthetic samples, maths only — not a speed claim)"}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--self-test", action="store_true")
    ap.add_argument("--samples")
    ap.add_argument("--score-transcripts")
    ap.add_argument("--check-fixtures", action="store_true")
    args = ap.parse_args(argv)
    if args.self_test:
        print(json.dumps(self_test(), indent=2))
    elif args.samples:
        data = json.loads(Path(args.samples).read_text("utf-8"))
        print(json.dumps(latency_report(data), indent=2))
    elif args.score_transcripts:
        data = json.loads(Path(args.score_transcripts).read_text("utf-8"))
        print(json.dumps(accuracy_report(data), indent=2))
    elif args.check_fixtures:
        result = check_fixtures()
        print(json.dumps(result, indent=2))
        return 0 if result["status"] == "PASS" else 1
    else:
        ap.print_help()
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
