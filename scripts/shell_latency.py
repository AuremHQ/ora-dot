"""Shell V2 S0/S7 — spawn→result latency harness.

Echo-class fixture command ko N baar chalakar p50/p95 napta hai.
Gate BASELINE-RELATIVE hai: S0 baseline se worse = red; absolute
numbers sirf report hote hain (machine-dependent). Re-baseline sirf
PR + Teji GO se — silent drift banned.

Usage: python scripts/shell_latency.py [--runs 20] [--write-baseline]
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import statistics
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import shell_run

BASELINE = Path(__file__).with_name("shell_latency_baseline.json")


def measure(runs: int = 20) -> dict:
    shell = "powershell" if os.name == "nt" else "bash"
    cmd = "Write-Output ok" if os.name == "nt" else "echo ok"
    times = []
    with tempfile.TemporaryDirectory() as td:
        settings = SimpleNamespace(workdir=td, data_dir=td,
                                   tool_timeout_seconds=30)
        for _ in range(runs):
            t0 = time.perf_counter()
            r = shell_run.run(settings, cmd, shell=shell)
            times.append((time.perf_counter() - t0) * 1000)
            assert r["ok"], r
    times.sort()
    return {
        "runs": runs, "shell": shell, "command": cmd,
        "p50_ms": round(statistics.median(times), 1),
        "p95_ms": round(times[min(runs - 1, int(runs * 0.95))], 1),
        "min_ms": round(times[0], 1), "max_ms": round(times[-1], 1),
        "machine": platform.platform(),
        "defender": "n/a (non-Windows)" if os.name != "nt"
                    else "unknown — PC par stamp karo",
        "detection": shell_run.detection_matrix(),
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--runs", type=int, default=20)
    ap.add_argument("--write-baseline", action="store_true")
    args = ap.parse_args()
    result = measure(args.runs)
    print(json.dumps(result, indent=2))
    if args.write_baseline:
        BASELINE.write_text(json.dumps(result, indent=2) + "\n")
        print(f"baseline likha: {BASELINE}")
        return 0
    if BASELINE.exists():
        base = json.loads(BASELINE.read_text())
        worse = result["p95_ms"] > base["p95_ms"] * 1.5
        print(f"baseline p95 {base['p95_ms']}ms, ab {result['p95_ms']}ms "
              f"-> {'RED (worse)' if worse else 'green'}")
        return 1 if worse else 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
