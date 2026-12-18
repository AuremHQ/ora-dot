"""V7 — speaker recognition (Teji, 2026-12-18 15:56, VOICE+VISION
pack v1.2). Enrollment flow + encrypted embedding vault + permission
gate, bina koi model download kiye.

Chain: mic utterance -> embedder (asal model, Teji GO ke baad) ->
embedding -> vault ke enrolled embeddings se cosine -> tier
(HIGH/MED/LOW) -> permission (full/guest/custom) -> scope decision
-> live_voice turn (guest personal refuse, agent chalta hi nahi).

SACH LABEL: asal speaker model abhi download NAHI hua hai — download
bina Teji ke alag GO ke banned hai (MODEL_CANDIDATES list neeche hai,
license/size/CPU ke saath). Abhi sirf MockEmbedder hai: deterministic
FAKE embedding jo fixture chalata hai, asal awaaz pehchanta NAHI hai.
Har profile/decision par ``mock`` flag sach batata hai. Asal
enrollment proof model GO ke baad hi hoga.

Hard rules (Teji):
* Vault me SIRF embedding, encrypted (vault.py wala Fernet key,
  DPAPI-wrapped Windows par). Raw audio zero-retention: sample
  embed hote hi bhool jaya jata hai, disk par kabhi nahi.
* Max 8 speakers. Permissions: full / guest / custom (scopes).
* Tiers: HIGH >= 0.60, MED >= 0.40, warna LOW = ajnabi/guest.
  (Threshold placeholder hain — asal model par Teji ki awaaz se
  calibrate honge, tab tak MED par personal band hai.)
* Hysteresis 30s: pehchana speaker turant flip nahi hota; 30s ke
  andar challenger ko HIGH + margin chahiye. LOW ajnabi par
  hysteresis nahi — turant guest (safety pehle).
* Guest mode: personal refuse. Hard-gate kaam voice se KABHI nahi,
  full/HIGH par bhi nahi — approval card ka tap hi approval hai.
* Guest ki boli hui "haan" = NO, audit event ke saath.
* Fallback lockout banned: vault corrupt / model band / embedding
  na aaye to Dot band nahi hota — general chalega, personal band,
  koi exception bahar nahi.
* Delete drill: speaker delete ke baad 0 residue verify hota hai.
"""

from __future__ import annotations

import json
import math
import os
import time
import uuid
from pathlib import Path

from . import voice_task_loop

MAX_SPEAKERS = 8
HYSTERESIS_SECONDS = 30.0
HYSTERESIS_MARGIN = 0.10
TIER_HIGH_MIN = 0.60
TIER_MED_MIN = 0.40
ENROLLMENT_SAMPLES = 3
MIN_SAMPLE_BYTES = 16000  # ~0.5s PCM16 16kHz
VAULT_FILENAME = "speakers.vault.enc"

PERMISSIONS = ("full", "guest", "custom")
SCOPES = ("general", "personal", "device", "hard_gate")
# guest ko sirf general; custom ko hard_gate kabhi nahi; full ko
# hard_gate bhi voice se nahi (neeche gate me hard rule hai).
_GUEST_SCOPES = ("general",)
_CUSTOM_FORBIDDEN = ("hard_gate",)

ENROLLMENT_PROMPTS = (
    "Apna naam bolo: mera naam ... hai",
    "Ye bolo: Dot, aaj ka din kaisa hai",
    "Ye bolo: meri awaaz hi meri pehchan hai",
)

# Download GO list — koi bhi model bina Teji ke alag GO ke download
# nahi hoga. Size/license 2026-12-18 web check par hai; GO ke time
# exact file + SHA pin hoga. Recommendation: 3D-Speaker ERes2Net-base
# ONNX — Apache-2.0 saaf hai aur sherpa-onnx runtime PC par pehle se
# proven hai (silero_vad), torch kheenchna nahi padega.
MODEL_CANDIDATES = (
    {
        "name": "3D-Speaker ERes2Net-base",
        "source": "modelscope/3D-Speaker (sherpa-onnx ONNX export)",
        "license": "Apache-2.0 (code + weights)",
        "size_mb": 40,
        "embedding_dim": 512,
        "cpu": "ONNX/sherpa-onnx CPU, torch nahi chahiye; "
               "6.61M params, halka",
        "download_go_required": True,
        "recommended": True,
    },
    {
        "name": "WeSpeaker ResNet34-LM",
        "source": "Wespeaker/wespeaker-voxceleb-resnet34-LM (ONNX)",
        "license": "Weights CC-BY-4.0 (attribution zaroori), "
                   "code Apache-2.0",
        "size_mb": 26,
        "embedding_dim": 256,
        "cpu": "ONNX CPU, torch nahi chahiye; 6.6M params, sabse halka",
        "download_go_required": True,
        "recommended": False,
    },
    {
        "name": "SpeechBrain ECAPA-TDNN",
        "source": "speechbrain/spkrec-ecapa-voxceleb",
        "license": "Apache-2.0 (code + weights); VoxCeleb training "
                   "data ka non-commercial caveat note karo",
        "size_mb": 89,
        "embedding_dim": 192,
        "cpu": "CPU chalega par torch + speechbrain heavy dependency "
               "kheenchega",
        "download_go_required": True,
        "recommended": False,
    },
)


class SpeakerError(ValueError):
    """Enrollment/vault ki saaf galti — user ko dikhane layak."""


def _normalize(vec) -> list[float]:
    vals = [float(v) for v in vec]
    norm = math.sqrt(sum(v * v for v in vals))
    if norm == 0.0 or not math.isfinite(norm):
        raise SpeakerError("embedding khali/invalid hai")
    return [v / norm for v in vals]


def cosine(a, b) -> float:
    if len(a) != len(b) or not a:
        return 0.0
    return sum(x * y for x, y in zip(a, b))


def tier_for(score: float) -> str:
    if score >= TIER_HIGH_MIN:
        return "HIGH"
    if score >= TIER_MED_MIN:
        return "MED"
    return "LOW"


class MockEmbedder:
    """FAKE embedder — fixture ke liye. Asal awaaz NAHI pehchanta:
    same bytes = same vector, bas. Asal model Teji GO ke baad isi
    interface par lagega (embed(pcm16_bytes) -> normalized vector).
    """

    is_mock = True
    model_id = "mock-fixture-embedder"
    embedding_dim = 192

    def embed(self, pcm: bytes) -> list[float]:
        # Fixture trick: fixed positions ke byte pattern se vector.
        # Chhota variant (volume shift jaisa) pehchan nahi todta,
        # alag seed = alag pattern. Asal awaaz se iska koi lena
        # dena nahi hai — wahi sach label hai.
        if not pcm:
            raise SpeakerError("khali audio sample")
        sampled = [pcm[(i * 41) % len(pcm)]
                   for i in range(self.embedding_dim)]
        mean = sum(sampled) / len(sampled)
        return _normalize([b - mean for b in sampled])


def _validate_permission(permission: str, allowed_scopes) -> list[str]:
    permission = (permission or "").strip().lower()
    if permission not in PERMISSIONS:
        raise SpeakerError(
            f"permission {permission!r} galat hai — "
            f"{'/'.join(PERMISSIONS)} me se ek")
    scopes = [str(s).strip().lower() for s in (allowed_scopes or [])]
    for s in scopes:
        if s not in SCOPES:
            raise SpeakerError(f"scope {s!r} galat hai")
    if permission == "guest":
        if set(scopes) - set(_GUEST_SCOPES):
            raise SpeakerError(
                "guest ko personal/device/hard_gate scope nahi mil sakta")
        return list(_GUEST_SCOPES)
    if permission == "custom":
        if set(scopes) & set(_CUSTOM_FORBIDDEN):
            raise SpeakerError("custom ko hard_gate scope kabhi nahi")
        if not scopes:
            raise SpeakerError("custom permission ke liye scopes chahiye")
        return sorted(set(scopes) | {"general"})
    return [s for s in SCOPES if s != "hard_gate"]


class EmbeddingVault:
    """Encrypted embedding vault: poori file ek Fernet blob hai
    (vault.py ka key, Windows par DPAPI-wrapped). Andar sirf
    embedding + naam/permission hai — raw audio kabhi nahi.
    """

    def __init__(self, data_dir):
        self.data_dir = Path(data_dir)
        self.path = self.data_dir / VAULT_FILENAME

    # -- crypto (lazy: cryptography import sirf vault use par) -----
    def _fernet(self):
        from cryptography.fernet import Fernet

        from . import vault as vault_mod

        self.data_dir.mkdir(parents=True, exist_ok=True)
        return Fernet(vault_mod.get_key(self.data_dir))

    def _load(self) -> dict:
        if not self.path.exists():
            return {"version": 1, "speakers": []}
        raw = self.path.read_bytes()
        try:
            plain = self._fernet().decrypt(raw)
            data = json.loads(plain.decode("utf-8"))
        except Exception as exc:  # corrupt = saaf error, chup nahi
            raise SpeakerError(
                "speaker vault khul nahi raha (corrupt ya key badli)"
            ) from exc
        if not isinstance(data, dict) or "speakers" not in data:
            raise SpeakerError("speaker vault ka format galat hai")
        return data

    def _save(self, data: dict) -> None:
        blob = self._fernet().encrypt(
            json.dumps(data, ensure_ascii=False).encode("utf-8"))
        self.data_dir.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(self.path.name + ".tmp")
        fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC,
                     0o600)
        try:
            os.write(fd, blob)
        finally:
            os.close(fd)
        os.replace(tmp, self.path)

    # -- public -----------------------------------------------------
    def count(self) -> int:
        return len(self._load()["speakers"])

    def list_speakers(self) -> list[dict]:
        """Profile list — embedding KABHI bahar nahi jata."""
        return [self._public(s) for s in self._load()["speakers"]]

    @staticmethod
    def _public(s: dict) -> dict:
        return {
            "speaker_id": s["speaker_id"],
            "display_name": s["display_name"],
            "permission": s["permission"],
            "allowed_scopes": list(s["allowed_scopes"]),
            "model_id": s["model_id"],
            "mock": bool(s["mock"]),
            "created_at": s["created_at"],
        }

    def add_speaker(self, *, display_name: str, permission: str,
                    allowed_scopes, embedding, model_id: str,
                    mock: bool) -> dict:
        name = (display_name or "").strip()
        if not name:
            raise SpeakerError("speaker ka naam khali hai")
        scopes = _validate_permission(permission, allowed_scopes)
        data = self._load()
        if len(data["speakers"]) >= MAX_SPEAKERS:
            raise SpeakerError(
                f"max {MAX_SPEAKERS} speakers ho gaye — pehle ek "
                "delete karo")
        if any(s["display_name"].lower() == name.lower()
               for s in data["speakers"]):
            raise SpeakerError(f"{name!r} pehle se enrolled hai")
        record = {
            "speaker_id": "spk-" + uuid.uuid4().hex[:12],
            "display_name": name,
            "permission": permission.strip().lower(),
            "allowed_scopes": scopes,
            "embedding": _normalize(embedding),
            "model_id": model_id,
            "mock": bool(mock),
            "created_at": time.time(),
        }
        data["speakers"].append(record)
        self._save(data)
        return self._public(record)

    def identify(self, embedding) -> dict | None:
        """Sabse qareeb enrolled speaker + cosine score, ya None."""
        vec = _normalize(embedding)
        best = None
        for s in self._load()["speakers"]:
            if len(s["embedding"]) != len(vec):
                continue  # doosre model ka embedding — compare nahi
            score = cosine(vec, s["embedding"])
            if best is None or score > best["score"]:
                best = {**self._public(s), "score": score,
                        "tier": tier_for(score)}
        return best

    def delete(self, speaker_id: str) -> dict:
        """Delete drill: hatao, phir disk scan karke 0 residue
        verify karo (naam/id plaintext kahin nahi bacha)."""
        data = self._load()
        target = next((s for s in data["speakers"]
                       if s["speaker_id"] == speaker_id), None)
        if target is None:
            raise SpeakerError(f"speaker {speaker_id!r} mila nahi")
        data["speakers"] = [s for s in data["speakers"]
                            if s["speaker_id"] != speaker_id]
        self._save(data)
        residue = 0
        needles = [target["display_name"].encode(),
                   speaker_id.encode()]
        for p in self.data_dir.rglob("*"):
            if p.is_file():
                blob = p.read_bytes()
                residue += sum(blob.count(n) for n in needles)
        still = any(s["speaker_id"] == speaker_id
                    for s in self._load()["speakers"])
        if still:
            residue += 1
        return {"deleted": True, "speaker_id": speaker_id,
                "residue": residue, "verified": residue == 0}


class EnrollmentSession:
    """Enrollment flow: consent -> 3 prompts, har sample turant
    embed hota hai aur raw audio bhool jaya jata hai (zero-
    retention) -> embeddings ka average vault me encrypted.
    """

    def __init__(self, vault: EmbeddingVault, embedder, *,
                 display_name: str, permission: str,
                 allowed_scopes=None, consent: bool = False):
        if not consent:
            raise SpeakerError(
                "consent bina enrollment nahi — pehle speaker ki "
                "saaf haan lo")
        # permission/scopes pehle hi validate — sample lene ke baad
        # fail hona bekaar hai
        _validate_permission(permission, allowed_scopes)
        self.vault = vault
        self.embedder = embedder
        self.display_name = display_name
        self.permission = permission
        self.allowed_scopes = allowed_scopes
        self.prompts = list(ENROLLMENT_PROMPTS[:ENROLLMENT_SAMPLES])
        self._embeddings: list[list[float]] = []

    @property
    def samples_done(self) -> int:
        return len(self._embeddings)

    @property
    def next_prompt(self) -> str | None:
        if self.samples_done >= ENROLLMENT_SAMPLES:
            return None
        return self.prompts[self.samples_done]

    def add_sample(self, pcm: bytes) -> dict:
        if self.samples_done >= ENROLLMENT_SAMPLES:
            raise SpeakerError("samples pure ho gaye — finish karo")
        if not pcm or len(pcm) < MIN_SAMPLE_BYTES:
            raise SpeakerError(
                f"sample bahut chhota hai — kam se kam "
                f"{MIN_SAMPLE_BYTES} bytes (~0.5s) bolo")
        vec = self.embedder.embed(pcm)
        pcm = b""  # raw audio yahi khatam, store kahin nahi
        self._embeddings.append(_normalize(vec))
        return {"samples_done": self.samples_done,
                "samples_total": ENROLLMENT_SAMPLES,
                "next_prompt": self.next_prompt}

    def cancel(self) -> None:
        self._embeddings = []

    def finish(self) -> dict:
        if self.samples_done < ENROLLMENT_SAMPLES:
            raise SpeakerError(
                f"sirf {self.samples_done}/{ENROLLMENT_SAMPLES} "
                "samples aaye — enrollment adhoora hai")
        dim = len(self._embeddings[0])
        avg = [sum(e[i] for e in self._embeddings) / len(self._embeddings)
               for i in range(dim)]
        profile = self.vault.add_speaker(
            display_name=self.display_name,
            permission=self.permission,
            allowed_scopes=self.allowed_scopes,
            embedding=avg,
            model_id=getattr(self.embedder, "model_id", "unknown"),
            mock=bool(getattr(self.embedder, "is_mock", False)))
        self._embeddings = []
        return profile


class SpeakerGate:
    """Har utterance ka faisla: kaun bola, tier kya, scope chalega
    ya nahi. Fail-honest + lockout banned: kuch bhi toote to guest-
    general (Dot chalega, personal band), exception bahar nahi.
    """

    def __init__(self, vault: EmbeddingVault, *, audit_sink=None,
                 embedder=None, clock=time.monotonic):
        self.vault = vault
        self.audit_sink = audit_sink
        self.embedder = embedder
        self.clock = clock
        self._current: dict | None = None
        self._switched_at: float = 0.0

    def _audit(self, kind: str, detail: str) -> None:
        if self.audit_sink is not None:
            try:
                self.audit_sink({"kind": kind, "detail": detail,
                                 "actor": "speaker_gate"})
            except Exception:  # noqa: BLE001, S110 — audit fail gate ko nahi rokega
                pass  # audit fail = gate fail nahi (lockout banned)

    def _decision(self, *, allowed, mode, tier, reason, match=None,
                  hysteresis_held=False) -> dict:
        return {
            "allowed": allowed,
            "mode": mode,
            "tier": tier,
            "reason": reason,
            "speaker_id": (match or {}).get("speaker_id"),
            "display_name": (match or {}).get("display_name"),
            "permission": (match or {}).get("permission"),
            "score": (match or {}).get("score"),
            "mock": bool((match or {}).get(
                "mock", getattr(self.embedder, "is_mock", False))),
            "hysteresis_held": hysteresis_held,
            # voice_task_loop ke liye role: sirf full = owner
            "role": "owner" if mode == "full" else "guest",
        }

    def authorize(self, embedding, *, scope: str = "general",
                  transcript: str | None = None,
                  pending_gate: str | None = None,
                  now: float | None = None) -> dict:
        scope = (scope or "general").strip().lower()
        if scope not in SCOPES:
            scope = "personal"  # ajnabi scope = sabse sakht
        now = self.clock() if now is None else now

        # Hard-gate voice se kabhi nahi — full/HIGH par bhi nahi.
        if scope == "hard_gate":
            self._audit("speaker_hard_gate_refused",
                        "hard-gate kaam voice se manga gaya")
            return self._decision(
                allowed=False, mode="guest", tier="LOW",
                reason="hard_gate_never_voice")

        match = None
        fallback = False
        if embedding is None:
            fallback = True
        else:
            try:
                match = self.vault.identify(embedding)
            except Exception:  # noqa: BLE001 — lockout banned, fallback guest-general
                fallback = True
        if fallback or match is None:
            # Lockout banned: general chalega, baaki band.
            if transcript and self._is_guest_haan(
                    transcript, pending_gate):
                return self._guest_haan_refusal()
            return self._decision(
                allowed=(scope == "general"), mode="guest",
                tier="LOW",
                reason=("fallback_no_lockout" if fallback
                        else "no_speaker_enrolled"))

        tier = match["tier"]
        if tier == "LOW":
            # Ajnabi: hysteresis nahi, turant guest.
            self._current = None
            if transcript and self._is_guest_haan(
                    transcript, pending_gate):
                return self._guest_haan_refusal(match)
            return self._decision(
                allowed=(scope == "general"), mode="guest",
                tier="LOW", reason="unknown_speaker_guest",
                match=match)

        # Hysteresis: 30s ke andar challenger tabhi switch kare jab
        # HIGH ho aur incumbent se margin se aage ho.
        held = False
        if (self._current is not None
                and self._current["speaker_id"] != match["speaker_id"]
                and now - self._switched_at < HYSTERESIS_SECONDS):
            strong = (tier == "HIGH" and match["score"]
                      >= self._current.get("score", 0.0)
                      + HYSTERESIS_MARGIN)
            if not strong:
                match = self._current
                tier = match["tier"]
                held = True
        if not held and (self._current is None
                         or self._current["speaker_id"]
                         != match["speaker_id"]):
            self._switched_at = now
        self._current = match

        mode = match["permission"]
        if mode != "full" and transcript and self._is_guest_haan(
                transcript, pending_gate):
            return self._guest_haan_refusal(match)
        if tier == "MED" and scope != "general":
            # MED pehchan par personal/device nahi khulta.
            return self._decision(
                allowed=False, mode=mode, tier=tier,
                reason="med_tier_scope_refused", match=match,
                hysteresis_held=held)
        allowed = scope in match["allowed_scopes"]
        return self._decision(
            allowed=allowed, mode=mode, tier=tier,
            reason=("ok" if allowed else "scope_not_permitted"),
            match=match, hysteresis_held=held)

    @staticmethod
    def _is_guest_haan(transcript: str,
                       pending_gate: str | None) -> bool:
        plan = voice_task_loop.plan_voice_command(
            transcript, role="guest", pending_gate=pending_gate)
        return plan["intent"] == "confirm"

    def _guest_haan_refusal(self, match=None) -> dict:
        self._audit(
            "speaker_guest_haan_refused",
            "guest/ajnabi ki boli hui haan approval nahi mani gayi")
        return self._decision(
            allowed=False, mode="guest",
            tier=(match or {}).get("tier", "LOW"),
            reason="guest_haan_not_approval", match=match)
