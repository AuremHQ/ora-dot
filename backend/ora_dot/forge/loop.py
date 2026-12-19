"""Forge Loop Darja1 core (Self-Ability v3, F2): gap-hash UNIQUE
claim (INSERT OR IGNORE, Fix5 duplicate race) + queue (P6),
budget 25/15min/500MB + deadline par task bina skill jaari, baad me
notify (P5), 3 fail=24h cooldown, gates scan/lint(P17)/schema(P3)/
probe(P1)+output(P12), F3 darwaze authorize_forge/register_gate
(PR #204) maujood hon to unhi se, model-yield (P11), persistence
restart resume/clean-abort (P15), taxonomy (P16), Darja1 auto-
register opt-out (P9), version pinning. Ek gate fail=register nahi.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
import time
import uuid
from pathlib import Path

from ..sandbox_dev_loop import ForgeBudget, mask_secrets
from . import gates
from .manifest import ManifestError, validate_manifest
from .registry import RegistryError

FAILURE_KINDS = (
    "budget_exhausted", "timeout", "lint_fail", "scan_fail",
    "probe_fail", "schema_fail", "test_fail", "manifest_invalid",
    "generator_error", "cooldown", "duplicate_version", "not_darja1",
    "disk_exceeded", "restart_abort", "injection_blocked",
    "trigger_collision", "internal",
)

COOLDOWN_SECONDS = 24 * 3600
MAX_CONSECUTIVE_FAILS = 3
_ACTIVE = ("queued", "running", "paused_yield")
_DONE = ("registered", "awaiting_opt_in", "failed", "aborted_restart")

def _f3_doors():
    """F3 darwaze agar merged hon; warna (None, None)."""
    try:
        from . import injection_guard, runtime_monitor
        return injection_guard.authorize_forge, \
            runtime_monitor.register_gate
    except ImportError:
        return None, None

def _version_tuple(version: str) -> tuple:
    return tuple(int(p) for p in version.split("."))

def gap_hashes(gap_id: str, description: str) -> list[str]:
    """Ek job ke do claim hash: gap_id wala aur ability-key wala.

    gap_id har gap-check par naya uuid hota hai, isliye sirf
    gap_id par lock duplicate kabhi pakadta hi nahi tha (Fix5).
    Ability-key = description ka pehla hissa ("reason | user
    task: ..." me reason) — wahi ability, chahe user ke shabd
    alag hon, ek hi hash. Dono hash claim hote hain: API ka
    wahi-gap_id wala vaada bhi, chat ka wahi-ability wala bhi.
    """
    key = str(description).split(" | user task:")[0]
    key = " ".join(key.lower().split())
    hashes = [hashlib.sha256(
        f"gap:{gap_id}".encode()).hexdigest()]
    if key:
        hashes.append(hashlib.sha256(
            f"key:{key}".encode()).hexdigest())
    return hashes

class ForgeLoop:
    """Background Darja1 forge. ``generator(prompt) -> files dict``
    ek model call hai; prompt = {gap_id, description, attempt,
    history:[{kind, detail}]}. Files: skill.json/skill.py/
    test_skill.py/README.md."""

    def __init__(self, registry, state_path, generator,
                 budget: ForgeBudget | None = None, notify=None,
                 clock=time.time):
        self.registry = registry
        self.state_path = Path(state_path)
        self.generator = generator
        self.budget = budget or ForgeBudget()
        self.notify = notify
        self._clock = clock
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self._user_turn = threading.Event()   # set = user turn active
        self._stopped = False
        self._state = self._load_state()
        self._claims_path = self.state_path.parent / \
            "forge-jobs.sqlite3"
        self._init_claims()
        self._recover()
        self._worker = threading.Thread(
            target=self._work, name="ora-forge-loop", daemon=True)
        self._worker.start()
        self._wake.set()

    # -- state (P15) ---------------------------------------------------

    def _load_state(self) -> dict:
        try:
            data = json.loads(self.state_path.read_text("utf-8"))
            if isinstance(data, dict) and isinstance(
                    data.get("jobs"), list):
                data.setdefault("consecutive_fails", 0)
                data.setdefault("cooldown_until", 0)
                data.setdefault("opt_out", False)
                data.setdefault("audit", [])
                return data
        except (OSError, ValueError):
            pass
        return {"jobs": [], "consecutive_fails": 0,
                "cooldown_until": 0, "opt_out": False, "audit": []}

    # -- gap-hash claim (Fix5 duplicate race) --------------------------

    def _claims_conn(self) -> sqlite3.Connection:
        self._claims_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self._claims_path), timeout=10)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=5000")
        return conn

    def _init_claims(self) -> None:
        """Claim table: gap_hash UNIQUE (PRIMARY KEY). Sirf active
        job ke claim rehte hain; finish par release. Purani state
        (claim table se pehle ki) ke active job yahan seed hote
        hain, taaki upgrade ke baad bhi duplicate na bane."""
        conn = self._claims_conn()
        try:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS forge_job_claims ("
                "gap_hash TEXT PRIMARY KEY, "
                "job_id TEXT NOT NULL, "
                "created_at REAL NOT NULL)")
            for job in self._state["jobs"]:
                if job.get("status") in _ACTIVE:
                    for h in gap_hashes(job.get("gap_id", ""),
                                        job.get("description", "")):
                        conn.execute(
                            "INSERT OR IGNORE INTO forge_job_claims"
                            " (gap_hash, job_id, created_at)"
                            " VALUES (?, ?, ?)",
                            (h, job["id"], self._clock()))
                else:
                    conn.execute(
                        "DELETE FROM forge_job_claims"
                        " WHERE job_id = ?", (job["id"],))
            conn.commit()
        finally:
            conn.close()

    def _claim_locked(self, hashes: list[str], job_id: str,
                      now: float) -> str | None:
        """Saare hash ek transaction me INSERT OR IGNORE. Sab lag
        gaye to None (ye job owner hai). Ek bhi pehle se tha to
        us owner ka job_id — partial insert rollback, naya job
        nahi banta. Caller ke paas self._lock hota hai; sqlite
        UNIQUE doosre instance/process ke saath bhi atomic hai."""
        conn = self._claims_conn()
        try:
            conn.execute("BEGIN IMMEDIATE")
            for h in hashes:
                cur = conn.execute(
                    "INSERT OR IGNORE INTO forge_job_claims"
                    " (gap_hash, job_id, created_at) VALUES (?, ?, ?)",
                    (h, job_id, now))
                if cur.rowcount == 0:
                    row = conn.execute(
                        "SELECT job_id FROM forge_job_claims"
                        " WHERE gap_hash = ?", (h,)).fetchone()
                    conn.rollback()
                    return row[0] if row else job_id
            conn.commit()
            return None
        finally:
            conn.close()

    def _release_claims(self, job_id: str) -> None:
        conn = self._claims_conn()
        try:
            conn.execute(
                "DELETE FROM forge_job_claims WHERE job_id = ?",
                (job_id,))
            conn.commit()
        finally:
            conn.close()

    def _save_locked(self) -> None:
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self._state), encoding="utf-8")
        tmp.replace(self.state_path)     # atomic

    def _recover(self) -> None:
        """Restart: chal raha job clean-abort, queued resume (P15)."""
        changed = False
        for job in self._state["jobs"]:
            if job.get("status") in ("running", "paused_yield"):
                job["status"] = "aborted_restart"
                job["failure_kind"] = "restart_abort"
                job["message"] = ("forge clean-aborted on restart; "
                                  "no half-finished skill was registered")
                job["updated_at"] = self._clock()
                self._release_claims(job["id"])
                changed = True
        if changed:
            with self._lock:
                self._save_locked()

    # -- public ---------------------------------------------------------

    def submit(self, gap_id: str, description: str,
               deadline_seconds: float | None = None,
               source: str = "user", external_text: str = "") -> dict:
        """Gap submit karo. Wahi gap/ability ka active job pehle
        se ho to naya job NAHI — wahi job wapas + audit entry
        "forge_duplicate_skipped". Faisla gap-hash UNIQUE claim
        (INSERT OR IGNORE) karta hai, check-then-act nahi: 2
        simultaneous submit = exactly 1 job. F3 authorize_forge
        maujood ho to forge sirf user ke task se shuru hota hai."""
        authorize, _ = _f3_doors()
        now = self._clock()
        hashes = gap_hashes(gap_id, description)
        job_id = "forge-" + uuid.uuid4().hex[:12]
        with self._lock:
            owner = self._claim_locked(hashes, job_id, now)
            if owner is not None:
                self._state["audit"].append({
                    "kind": "forge_duplicate_skipped",
                    "job_id": owner, "gap_id": gap_id,
                    "gap_hash": hashes[-1], "at": now})
                self._state["audit"] = self._state["audit"][-200:]
                self._save_locked()
                for job in self._state["jobs"]:
                    if job["id"] == owner:
                        out = self._public_locked(job)
                        out["duplicate_skipped"] = True
                        return out
                # Claim hai par job is instance ki state me nahi
                # (doosra instance/process) — phir bhi naya job
                # nahi; owner id hi sach hai.
                return {"id": owner, "gap_id": gap_id,
                        "status": "queued",
                        "duplicate_skipped": True}
            job = {
                "id": job_id,
                "gap_id": gap_id,
                "gap_hash": hashes[-1],
                "description": mask_secrets(str(description))[:500],
                "status": "queued", "model_calls": 0,
                "stage": "queued", "progress_percent": 5,
                "failure_kind": "", "message": "in the queue",
                "skill_name": "", "task_continues_without_skill": False,
                "deadline_at": (now + deadline_seconds
                                if deadline_seconds else 0),
                "created_at": now, "updated_at": now,
            }
            if now < self._state["cooldown_until"]:
                # Cooldown me job queued dikha kar turant fail hota
                # tha aur reply 'queued 5%' jhooth bolta tha. Submit
                # par hi sach: failed/cooldown, caller wahi bolega.
                job["status"] = "failed"
                job["stage"] = "failed"
                job["failure_kind"] = "cooldown"
                job["message"] = (
                    "3 forge failures in a row — a 24h cooldown is "
                    "running; no model call will be made")
            elif authorize is not None:
                verdict = authorize(source, description, external_text)
                if not verdict.get("allowed"):
                    job["status"] = "failed"
                    job["stage"] = "failed"
                    job["failure_kind"] = "injection_blocked"
                    job["message"] = verdict.get("failure", {}).get(
                        "detail", "the forge trigger is not the user's task")
            self._state["jobs"].append(job)
            self._save_locked()
            if job["status"] not in _ACTIVE:
                # Turant fail (injection_blocked) — claim chhodo,
                # warna ye gap hamesha ke liye band ho jayega.
                self._release_claims(job_id)
            out = dict(job)
        self._wake.set()
        return out

    def get(self, job_id: str) -> dict | None:
        with self._lock:
            for job in self._state["jobs"]:
                if job["id"] == job_id:
                    return self._public_locked(job)
        return None

    def _public_locked(self, job: dict) -> dict:
        out = dict(job)
        # Popup (Teji 2026-12-16): purane job me bhi stage/percent
        # hamesha mile, taaki progress kabhi khaali na dikhe.
        out.setdefault("stage", out.get("status", "queued"))
        out.setdefault("progress_percent",
                       100 if out.get("status") in _DONE else 5)
        if out["status"] in _ACTIVE and out.get("deadline_at") \
                and self._clock() >= out["deadline_at"]:
            out["task_continues_without_skill"] = True
            out["message"] = ("deadline passed — the task continues without the skill; "
                              "once the skill is built and tested, "
                              "I will say so later")
        return out

    def wait(self, job_id: str, timeout: float = 60) -> dict:
        """Job khatm hone ya deadline/timeout tak ruko. Deadline par
        running job wapas milta hai task_continues_without_skill ke
        saath — caller task aage badhata hai, forge background me."""
        end = time.monotonic() + timeout
        first = self.get(job_id)
        if first is None:
            raise KeyError(job_id)
        # Deadline pehle se guzra ho to ye wait khatm hone tak rukta
        # hai (baad-me-bataunga wala rasta); deadline is wait ke
        # dauraan guzre to turant running job wapas.
        already_past = bool(first.get("task_continues_without_skill"))
        while True:
            job = self.get(job_id)
            if job is None:
                raise KeyError(job_id)
            if job["status"] in _DONE:
                return job
            if job.get("task_continues_without_skill") \
                    and not already_past:
                return job
            if time.monotonic() >= end:
                return job
            time.sleep(0.02)

    def status(self) -> dict:
        with self._lock:
            return {
                "jobs": [self._public_locked(j)
                         for j in self._state["jobs"]],
                "audit": list(self._state.get("audit", [])),
                "consecutive_fails": self._state["consecutive_fails"],
                "cooldown_until": self._state["cooldown_until"],
                "opt_out": self._state["opt_out"],
                "user_turn_active": self._user_turn.is_set(),
                "budget": {
                    "max_model_calls": self.budget.max_model_calls,
                    "max_seconds": self.budget.max_seconds,
                    "max_disk_bytes": self.budget.max_disk_bytes,
                },
            }

    def set_opt_out(self, opt_out: bool) -> None:
        """P9 opt-out: on ho to Darja1 bhi auto-register nahi."""
        with self._lock:
            self._state["opt_out"] = bool(opt_out)
            self._save_locked()

    def set_user_turn(self, active: bool) -> None:
        """P11 model-yield: user turn active = forge pause."""
        if active:
            self._user_turn.set()
        else:
            self._user_turn.clear()
            self._wake.set()

    def stop(self) -> None:
        self._stopped = True
        self._wake.set()

    # -- worker ----------------------------------------------------------

    def _work(self) -> None:
        while not self._stopped:
            job = None
            with self._lock:
                for cand in self._state["jobs"]:
                    if cand["status"] == "queued":
                        job = cand
                        break
            if job is None:
                self._wake.wait(0.5)
                self._wake.clear()
                continue
            self._run_job(job)

    def _update(self, job: dict, **fields) -> None:
        with self._lock:
            job.update(fields)
            job["updated_at"] = self._clock()
            self._save_locked()

    def _finish(self, job: dict, status: str, kind: str = "",
                message: str = "", skill_name: str = "") -> None:
        with self._lock:
            job.update(status=status, failure_kind=kind,
                       stage=status,
                       progress_percent=(100 if status in
                                         ("registered",
                                          "awaiting_opt_in")
                                         else job.get(
                                             "progress_percent", 5)),
                       message=mask_secrets(message)[:500],
                       skill_name=skill_name,
                       updated_at=self._clock())
            if status == "registered":
                self._state["consecutive_fails"] = 0
            elif status == "failed" and kind != "cooldown":
                self._state["consecutive_fails"] += 1
                if self._state["consecutive_fails"] >= \
                        MAX_CONSECUTIVE_FAILS:
                    self._state["cooldown_until"] = \
                        self._clock() + COOLDOWN_SECONDS
            self._save_locked()
            # Job khatm = claim release; wahi gap dobara submit
            # ho sakta hai (retry/upgrade wala rasta band nahi).
            self._release_claims(job["id"])
            out = dict(job)
        if self.notify is not None:
            try:
                self.notify(out)
            except Exception:  # noqa: BLE001 - notify fail forge na roke
                pass

    def _yield_to_user(self, job: dict, deadline: float) -> bool:
        """P11: user turn khatm hone tak ruko. False = budget time
        khatm, forge aage nahi badh sakta."""
        while self._user_turn.is_set() and not self._stopped:
            self._update(job, status="paused_yield", stage="paused",
                         message="user turn first — forge paused (P11)")
            if self._clock() >= deadline:
                return False
            time.sleep(0.02)
        return not self._stopped

    def _run_job(self, job: dict) -> None:
        now = self._clock()
        with self._lock:
            cooldown_until = self._state["cooldown_until"]
        if now < cooldown_until:
            self._finish(job, "failed", "cooldown",
                         "3 forge failures in a row — a 24h cooldown is "
                         "running; no model call will be made")
            return
        self._update(job, status="running", stage="starting",
                     progress_percent=15,
                     message="forge is running")
        started = self._clock()
        deadline = started + self.budget.max_seconds
        history = []
        last_kind, last_detail = "budget_exhausted", "budget exhausted"
        try:
            while job["model_calls"] < self.budget.max_model_calls:
                if self._clock() >= deadline:
                    last_kind, last_detail = "timeout", \
                        "15 min budget exhausted (P5)"
                    break
                if not self._yield_to_user(job, deadline):
                    last_kind, last_detail = "timeout", \
                        "budget time exhausted while yielding to the user turn (P11)"
                    break
                self._update(
                    job, status="running", stage="writing",
                    # Likhna 15-50% band me; gates 55% se aage.
                    progress_percent=min(
                        50, 15 + job["model_calls"] * 5),
                    message="writing the skill",
                    model_calls=job["model_calls"] + 1)
                try:
                    files = self.generator({
                        "gap_id": job["gap_id"],
                        "description": job["description"],
                        "attempt": job["model_calls"],
                        "history": list(history),
                    })
                except Exception as exc:  # noqa: BLE001 - model gira=taxonomy
                    last_kind = "generator_error"
                    last_detail = mask_secrets(
                        f"{type(exc).__name__}: {exc}")[:300]
                    history.append({"kind": last_kind,
                                    "detail": last_detail})
                    continue
                outcome = self._attempt(job, files)
                if outcome is None:
                    return          # registered / awaiting_opt_in
                last_kind, last_detail = outcome
                history.append({"kind": last_kind,
                                "detail": last_detail})
                if last_kind in ("disk_exceeded", "not_darja1",
                                 "duplicate_version",
                                 "trigger_collision"):
                    break           # dobara likhne se nahi sudhrega
        except Exception as exc:  # noqa: BLE001 - aadha register nahi
            self._finish(job, "failed", "internal",
                         mask_secrets(f"{type(exc).__name__}: {exc}"))
            return
        self._finish(job, "failed", last_kind, last_detail)

    def _attempt(self, job: dict, files):
        """Ek generated skill saare gates se guzaro. None = job khatm
        (registered/awaiting), warna (failure_kind, detail)."""
        if not isinstance(files, dict):
            return "generator_error", "the generator did not return a files dict"
        total = sum(len(str(v).encode("utf-8", "replace"))
                    for v in files.values())
        if total > self.budget.max_disk_bytes:
            return "disk_exceeded", \
                f"generated files {total} bytes > budget " \
                f"{self.budget.max_disk_bytes} (P5 500MB)"
        try:
            raw_manifest = files.get("skill.json", "")
            manifest_data = json.loads(raw_manifest) \
                if isinstance(raw_manifest, str) else raw_manifest
            manifest = validate_manifest(manifest_data)
        except (ValueError, ManifestError) as exc:
            return "manifest_invalid", mask_secrets(str(exc))[:300]
        if manifest["risk_class"] != "low" or \
                manifest["permissions"]["shell"]:
            return "not_darja1", \
                "Darja1 is low risk + shell=False only; this skill " \
                "will not auto-register; approval is needed"
        existing = self.registry.get(manifest["name"])
        if existing and _version_tuple(manifest["version"]) <= \
                _version_tuple(existing["version"]):
            return "duplicate_version", \
                f"{manifest['name']} {existing['version']} already exists; " \
                f"the new version must be higher (pinning)"
        code = str(files.get("skill.py", ""))
        for stage, percent, label, run_gate in (
                ("scan", 60, "safety scan",
                 lambda: gates.static_scan(code, manifest)),
                ("lint", 70, "lint check",
                 lambda: gates.lint_gate(code)),
                ("test", 80, "tests are running",
                 lambda: gates.run_schema_tests(files)),
                ("probe", 90, "probe by actually running it",
                 lambda: gates.behavior_probe(code, manifest))):
            self._update(job, stage=stage, progress_percent=percent,
                         message=label)
            result = run_gate()
            if not result.ok:
                return result.kind, result.detail
        with self._lock:
            opt_out = self._state["opt_out"]
        if opt_out:
            self._finish(job, "awaiting_opt_in", "",
                         "gates pass, but the auto-register opt-out is on "
                         "(P9) — not registered",
                         skill_name=manifest["name"])
            return None
        return self._register(job, manifest, code)

    def _register(self, job: dict, manifest: dict, code: str):
        """Register F3 register_gate se (maujood ho to), warna F2
        gates ke baad seedha registry. Version update snapshot-
        wala rasta F3 lifecycle se, warna registry.update_manifest."""
        self._update(job, stage="registering", progress_percent=95,
                     message="registering")
        _, register_gate = _f3_doors()
        try:
            if register_gate is not None and \
                    self.registry.get(manifest["name"]) is None:
                verdict = register_gate(self.registry, manifest, code,
                                        forge_cost=job["model_calls"])
                if not verdict.get("registered"):
                    failure = verdict.get("failure", {})
                    category = failure.get("category", "")
                    kind = {"TRIGGER_COLLISION": "trigger_collision",
                            "SCAN_FAILED": "scan_fail",
                            "PROBE_FAILED": "probe_fail",
                            "RUNTIME_ESCAPE": "probe_fail"}.get(
                                category, "internal")
                    return kind, failure.get("detail", "register_gate "
                                             "blocked it")
                entry = verdict["skill"]
            elif self.registry.get(manifest["name"]) is not None:
                try:
                    from . import lifecycle
                    entry = lifecycle.update_skill(
                        self.registry, manifest)
                except ImportError:
                    entry = self.registry.update_manifest(manifest)
            else:
                entry = self.registry.register(
                    manifest, forge_cost=job["model_calls"])
        except (ManifestError, RegistryError) as exc:
            return "manifest_invalid", mask_secrets(str(exc))[:300]
        for kind in ("test", "scan", "probe", "lint"):
            self.registry.set_status(entry["name"], kind, "pass")
        self._finish(job, "registered", "",
                     f"skill {entry['name']} {entry['version']} "
                     "Darja1 auto-registered, all gates pass",
                     skill_name=entry["name"])
        return None
