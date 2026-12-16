"""Chaos-proof forge session (Self-Ability Plan v3, F3, P15).

Ollama/model mid-forge mar jaye to: clean abort, aadhi skill register
nahi, aur session checkpoint se resume — pehle ho chuke stages dobara
nahi jalte (budget dobara nahi kharch hota).

Mechanism: har stage ke baad checkpoint file atomic likhi jati hai
(tmp + rename, aadhi file kabhi nahi). Model call fail ho to session
'aborted' state me checkpoint ke saath rukti hai, wajah P16 taxonomy
me. load() karke run() phir chalao to bache stages hi chalte hain.
abort() idempotent hai: band session ko dobara band karna crash nahi.
"""

import json
import os
from pathlib import Path

from . import failures


class ForgeSession:
    def __init__(self, checkpoint_path, gap: str, stages: list):
        self.path = Path(checkpoint_path)
        self.gap = gap
        self.stages = list(stages)
        self.results = {}
        self.model_calls = 0
        self.status = "pending"  # pending|running|aborted|completed
        self.failure = None

    # -- checkpoint ---------------------------------------------------

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(self.path.suffix + ".tmp")
        tmp.write_text(json.dumps({
            "gap": self.gap, "stages": self.stages,
            "results": self.results, "model_calls": self.model_calls,
            "status": self.status, "failure": self.failure,
        }), encoding="utf-8")
        os.replace(tmp, self.path)  # atomic: aadhi file kabhi nahi

    @classmethod
    def load(cls, checkpoint_path) -> "ForgeSession":
        data = json.loads(Path(checkpoint_path).read_text(
            encoding="utf-8"))
        sess = cls(checkpoint_path, data["gap"], data["stages"])
        sess.results = data.get("results", {})
        sess.model_calls = data.get("model_calls", 0)
        sess.status = data.get("status", "pending")
        sess.failure = data.get("failure")
        return sess

    # -- run / abort ----------------------------------------------------

    def run(self, model_call) -> dict:
        """Stages chalao. model_call(stage, results_so_far) -> result.
        Fail ho to clean abort + checkpoint; resume par bache stages."""
        if self.status == "completed":
            return self._out()
        self.status = "running"
        self.failure = None
        self._save()
        for stage in self.stages:
            if stage in self.results:
                continue  # resume: ho chuka stage dobara nahi jalta
            self.model_calls += 1  # call se pehle count: cap pakka
            try:
                self.results[stage] = model_call(
                    stage, dict(self.results))
            except Exception as exc:  # model mara = clean abort (P15)
                self.status = "aborted"
                self.failure = failures.classify(exc)
                self._save()
                return self._out()
            self._save()  # har stage ke baad checkpoint
        self.status = "completed"
        self._save()
        return self._out()

    def abort(self) -> dict:
        """Clean abort, idempotent. Completed session abort nahi hoti."""
        if self.status != "completed":
            self.status = "aborted"
            self._save()
        return self._out()

    def _out(self) -> dict:
        out = {
            "gap": self.gap,
            "status": self.status,
            "results": dict(self.results),
            "model_calls": self.model_calls,
            "stages_done": [s for s in self.stages if s in self.results],
        }
        if self.failure:
            out["failure"] = self.failure
        return out
