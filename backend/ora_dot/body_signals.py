"""V8 POINTING + BODY signal layer (VOICE+VISION pack v1.2,
Teji GO 2026-12-18 15:56 EST).

Bina download, bina camera: yeh sirf interface + fixture logic hai.
Asal detector (MediaPipe) Teji ke alag GO ke bina download NAHI hoga —
neeche MEDIAPIPE_DOWNLOAD_LIST sirf list hai, license/size ke saath.

Hard rules, code me bandhe hue:
- Derived numeric ONLY: detector is layer ko sirf numbers deta hai
  (landmark x/y 0..1, confidence, finger extension 0..1). Raw frame
  is API me hai hi nahi — Observation frame accept hi nahi karta.
- Frames persist KABHI nahi: is module me disk/network likhne ka
  koi rasta nahi hai. Signal payload bhi numeric-only hai.
- Gesture = NUDGE only, command kabhi nahi. Har nudge
  requires_voice_confirmation=True rakhta hai: Dot poochhega,
  user awaaz se haan bolega, tabhi kuch hoga.
- Hard-gate gesture BANNED: koi bhi gesture (open palm, fist,
  pointing, wave, hand raise) approval/merge/deploy/delete jaisi
  hard-gate cheez ko approve nahi kar sakta. gesture_approves_
  hard_gate hamesha False, require_hard_gate_approval hamesha raise.
- Camera off = layer chup, voice-only: observe() khaali tuple,
  koi error spam nahi, wave history saaf.
- CPU budget: frame-skip pehle, voice kabhi block nahi.

Signals: hand_raise, pointing, wave, open_palm, fist, body_presence.
Colours/UI is lane me untouched — yeh backend-only hai.
"""

from __future__ import annotations

import itertools
import math
from collections.abc import Sequence
from dataclasses import dataclass, field
from enum import Enum
from typing import Protocol

__all__ = [
    "MEDIAPIPE_DOWNLOAD_LIST",
    "BodyDetector",
    "BodyObservation",
    "BodySignal",
    "BodySignalKind",
    "BodySignalLayer",
    "CpuBudget",
    "DownloadItem",
    "FrameScheduler",
    "GestureHardGateBanned",
    "HandObservation",
    "Landmark",
    "Nudge",
    "NullDetector",
    "Observation",
    "PointHit",
    "PointTarget",
    "gesture_approves_hard_gate",
    "require_hard_gate_approval",
    "resolve_point",
    "resolve_pointing_ray",
]

MIN_CONFIDENCE = 0.5
WAVE_WINDOW_MS = 1500
WAVE_MIN_AMPLITUDE = 0.08
WAVE_MIN_REVERSALS = 2
POINT_RAY_EXTEND = 0.20  # tip se aage, normalized screen units


class BodySignalKind(Enum):
    HAND_RAISE = "hand_raise"
    POINTING = "pointing"
    WAVE = "wave"
    OPEN_PALM = "open_palm"
    FIST = "fist"
    BODY_PRESENCE = "body_presence"


class GestureHardGateBanned(Exception):
    """Gesture se hard-gate approval hamesha banned hai."""


# --- derived numeric observations (frame yahan aa hi nahi sakta) ------

@dataclass(frozen=True)
class Landmark:
    x: float  # 0..1, screen ke andar normalized
    y: float  # 0..1, upar 0, neeche 1
    confidence: float = 1.0


@dataclass(frozen=True)
class HandObservation:
    handedness: str  # "left" | "right"
    wrist: Landmark
    index_tip: Landmark
    index_base: Landmark
    middle_tip: Landmark
    pinky_tip: Landmark
    thumb_tip: Landmark
    palm_center: Landmark
    # thumb, index, middle, ring, pinky — har ek 0 (band) .. 1 (khula)
    finger_extension: tuple
    confidence: float = 1.0


@dataclass(frozen=True)
class BodyObservation:
    present: bool
    shoulder_left: Landmark | None = None
    shoulder_right: Landmark | None = None
    nose: Landmark | None = None
    confidence: float = 1.0


@dataclass(frozen=True)
class Observation:
    """Ek pal ke derived numbers. Frame field jaan-boojh ke nahi hai:
    frame pass karne ki koshish TypeError degi, chup-chaap store nahi."""

    hands: tuple = ()
    body: BodyObservation | None = None
    ts_ms: int = 0


class BodyDetector(Protocol):
    """Asal detector (kal ko MediaPipe adapter) is shape me fit hoga.
    Detector frame apne paas rakhega, bahar sirf Observation numbers."""

    def detect(self, ts_ms: int) -> Observation: ...


class NullDetector:
    """Model nahi / camera nahi: hamesha khaali numbers, koi error nahi."""

    def detect(self, ts_ms: int) -> Observation:
        return Observation(hands=(), body=None, ts_ms=ts_ms)


# --- signals + nudge ---------------------------------------------------

@dataclass(frozen=True)
class BodySignal:
    kind: BodySignalKind
    confidence: float
    ts_ms: int
    point: tuple | None = None       # pointing ka nishana (x, y) 0..1
    handedness: str | None = None
    target_id: str | None = None     # resolver se mila target, agar koi

    def to_payload(self) -> dict:
        """Persist/log ke liye sirf yahi shape ja sakta hai: numeric.
        Koi image, koi bytes, koi frame kabhi nahi."""
        payload = {
            "kind": self.kind.value,
            "confidence": round(float(self.confidence), 4),
            "ts_ms": int(self.ts_ms),
        }
        if self.point is not None:
            payload["point"] = [round(float(self.point[0]), 4),
                                round(float(self.point[1]), 4)]
        if self.handedness is not None:
            payload["handedness"] = self.handedness
        return payload

    def to_nudge(self) -> Nudge:
        return Nudge(signal=self.kind, target_id=self.target_id,
                     confidence=self.confidence, ts_ms=self.ts_ms)


@dataclass(frozen=True)
class Nudge:
    """Gesture ka EK hi output: nudge. Command field hamesha None,
    voice confirmation hamesha zaroori. Dot isse sirf 'user shayad
    X ki taraf ishara kar raha hai, poochh lo' samjhega."""

    signal: BodySignalKind
    target_id: str | None = None
    confidence: float = 0.0
    ts_ms: int = 0
    kind: str = field(default="nudge", init=False)
    command: None = field(default=None, init=False)
    requires_voice_confirmation: bool = field(default=True, init=False)


def gesture_approves_hard_gate(signal: BodySignal) -> bool:
    """Hamesha False. Open palm 'haan' nahi hai, fist 'roko' nahi hai —
    hard-gate (merge/deploy/delete/payment/approval) sirf awaaz +
    maujooda approval card se hoga, haath se kabhi nahi."""
    return False


def require_hard_gate_approval(signal: BodySignal) -> None:
    raise GestureHardGateBanned(
        "gesture hard-gate approve nahi kar sakta: "
        f"{signal.kind.value} sirf nudge hai, voice confirmation lo")


# --- pointing target resolver ------------------------------------------

@dataclass(frozen=True)
class PointTarget:
    id: str
    label: str
    rect: tuple  # (x0, y0, x1, y1), normalized 0..1

    @property
    def area(self) -> float:
        return max(0.0, self.rect[2] - self.rect[0]) * \
            max(0.0, self.rect[3] - self.rect[1])


@dataclass(frozen=True)
class PointHit:
    target_id: str
    inside: bool
    distance: float  # 0 jab andar, warna rect se doori


def _rect_distance(point, rect) -> float:
    dx = max(rect[0] - point[0], 0.0, point[0] - rect[2])
    dy = max(rect[1] - point[1], 0.0, point[1] - rect[3])
    return math.hypot(dx, dy)


def resolve_point(point, targets: Sequence[PointTarget],
                  tolerance: float = 0.05) -> PointHit | None:
    """Nishana kis target par hai: andar wala sabse chhota rect jeet-ta
    hai (overlap me inner button), warna tolerance ke andar sabse
    paas wala, warna None — galat target guess nahi hoga."""
    inside = [t for t in targets
              if t.rect[0] <= point[0] <= t.rect[2]
              and t.rect[1] <= point[1] <= t.rect[3]]
    if inside:
        best = min(inside, key=lambda t: t.area)
        return PointHit(target_id=best.id, inside=True, distance=0.0)
    near = [(t, _rect_distance(point, t.rect)) for t in targets]
    near = [(t, d) for t, d in near if d <= tolerance]
    if not near:
        return None
    best, dist = min(near, key=lambda td: td[1])
    return PointHit(target_id=best.id, inside=False, distance=dist)


def resolve_pointing_ray(origin, direction,
                         targets: Sequence[PointTarget]) -> PointHit | None:
    """Ungli ki disha wali ray (base -> tip aage) pehla rect jise
    kaat-ti hai wahi target. Peeche wala rect kabhi nahi milega."""
    norm = math.hypot(direction[0], direction[1])
    if norm == 0:
        return None
    dx, dy = direction[0] / norm, direction[1] / norm
    best = None  # (t, target)
    for t in targets:
        t_lo, t_hi = 0.0, math.inf
        ok = True
        for o, d, lo, hi in ((origin[0], dx, t.rect[0], t.rect[2]),
                             (origin[1], dy, t.rect[1], t.rect[3])):
            if abs(d) < 1e-9:
                if o < lo or o > hi:
                    ok = False
                    break
            else:
                a, b = (lo - o) / d, (hi - o) / d
                if a > b:
                    a, b = b, a
                t_lo, t_hi = max(t_lo, a), min(t_hi, b)
                if t_lo > t_hi:
                    ok = False
                    break
        if ok and (best is None or t_lo < best[0]):
            best = (t_lo, t)
    if best is None:
        return None
    return PointHit(target_id=best[1].id, inside=True, distance=best[0])


# --- CPU budget fixture -------------------------------------------------

@dataclass(frozen=True)
class CpuBudget:
    """Design budget: halki fps, chhota per-frame kharcha, degrade
    pehle frame-skip se. Voice path isse kabhi block nahi hoga —
    body layer hamesha peeche hate-ga, awaaz aage rahegi."""

    target_fps: float = 10.0
    max_ms_per_frame: float = 33.0
    degrade_order: tuple = ("skip_frames", "lower_resolution",
                            "pose_off_hand_only", "layer_off")
    blocks_voice: bool = field(default=False, init=False)


class FrameScheduler:
    """Budget fixture: camera 60fps de to bhi inference target_fps par
    chalega; inference slow ho to effective fps khud gir jayega aur
    fast hote hi wapas uth jayega. Koi queue nahi, purana frame drop."""

    def __init__(self, budget: CpuBudget = CpuBudget()):
        self.budget = budget
        self._last_accept_ms: int | None = None
        self._ema_infer_ms: float | None = None

    @property
    def degraded(self) -> bool:
        return (self._ema_infer_ms is not None
                and self._ema_infer_ms > self.budget.max_ms_per_frame)

    @property
    def effective_fps(self) -> float:
        if not self.degraded:
            return self.budget.target_fps
        scaled = self.budget.target_fps * \
            self.budget.max_ms_per_frame / self._ema_infer_ms
        return max(2.0, scaled)

    def accept(self, ts_ms: int, infer_ms: float) -> bool:
        if self._ema_infer_ms is None:
            self._ema_infer_ms = float(infer_ms)
        else:
            self._ema_infer_ms = 0.8 * self._ema_infer_ms + 0.2 * infer_ms
        interval = 1000.0 / self.effective_fps
        if (self._last_accept_ms is not None
                and ts_ms - self._last_accept_ms < interval - 1e-9):
            return False
        self._last_accept_ms = ts_ms
        return True


# --- layer ---------------------------------------------------------------

class BodySignalLayer:
    """Observation numbers -> signals. Camera off ho to poori chup:
    mode voice_only, observe khaali, errors khaali. State sirf wave
    ki chhoti numeric history hai — frame kabhi store nahi hota."""

    def __init__(self, camera_on: bool = False,
                 budget: CpuBudget = CpuBudget()):
        self._camera_on = bool(camera_on)
        self.budget = budget
        self.scheduler = FrameScheduler(budget)
        self.errors: tuple = ()
        self._palm_history: list = []  # (ts_ms, x) sirf numbers

    @property
    def mode(self) -> str:
        return "voice_plus_body" if self._camera_on else "voice_only"

    def set_camera(self, on: bool) -> None:
        self._camera_on = bool(on)
        self._palm_history.clear()  # band = purani harkat bhool jao

    def observe(self, obs: Observation,
                targets: Sequence[PointTarget] = ()) -> tuple:
        if not self._camera_on:
            return ()
        signals = []
        body = obs.body
        shoulder_y = None
        if body is not None and body.present \
                and body.confidence >= MIN_CONFIDENCE:
            signals.append(BodySignal(
                kind=BodySignalKind.BODY_PRESENCE,
                confidence=body.confidence, ts_ms=obs.ts_ms))
            ys = [s.y for s in (body.shoulder_left, body.shoulder_right)
                  if s is not None]
            shoulder_y = min(ys) if ys else None
        for hand in obs.hands:
            if hand.confidence < MIN_CONFIDENCE:
                continue
            signals.extend(self._hand_signals(hand, obs.ts_ms,
                                              shoulder_y, targets))
        return tuple(signals)

    def _hand_signals(self, hand, ts_ms, shoulder_y, targets):
        out = []
        ext = tuple(hand.finger_extension)
        raised = (hand.wrist.y < shoulder_y - 0.05) if shoulder_y is not None \
            else hand.wrist.y < 0.25
        if raised:
            out.append(BodySignal(BodySignalKind.HAND_RAISE,
                                  hand.confidence, ts_ms,
                                  handedness=hand.handedness))
        if len(ext) == 5 and min(ext) >= 0.6 and sum(ext) / 5 >= 0.75:
            out.append(BodySignal(BodySignalKind.OPEN_PALM,
                                  hand.confidence, ts_ms,
                                  handedness=hand.handedness))
        elif len(ext) == 5 and max(ext) <= 0.35:
            out.append(BodySignal(BodySignalKind.FIST,
                                  hand.confidence, ts_ms,
                                  handedness=hand.handedness))
        elif len(ext) == 5 and ext[1] >= 0.8 \
                and max(ext[2], ext[3], ext[4]) <= 0.4:
            point = self._pointing_point(hand)
            hit = resolve_point(point, targets) if targets else None
            out.append(BodySignal(BodySignalKind.POINTING,
                                  hand.confidence, ts_ms, point=point,
                                  handedness=hand.handedness,
                                  target_id=hit.target_id if hit else None))
        if raised and self._is_wave(hand.palm_center.x, ts_ms):
            out.append(BodySignal(BodySignalKind.WAVE,
                                  hand.confidence, ts_ms,
                                  handedness=hand.handedness))
            self._palm_history.clear()  # ek wave = ek signal
        return out

    @staticmethod
    def _pointing_point(hand) -> tuple:
        dx = hand.index_tip.x - hand.index_base.x
        dy = hand.index_tip.y - hand.index_base.y
        norm = math.hypot(dx, dy) or 1.0
        x = hand.index_tip.x + POINT_RAY_EXTEND * dx / norm
        y = hand.index_tip.y + POINT_RAY_EXTEND * dy / norm
        return (min(1.0, max(0.0, x)), min(1.0, max(0.0, y)))

    def _is_wave(self, x: float, ts_ms: int) -> bool:
        self._palm_history.append((ts_ms, x))
        self._palm_history = [(t, v) for t, v in self._palm_history
                              if ts_ms - t <= WAVE_WINDOW_MS]
        xs = [v for _, v in self._palm_history]
        if len(xs) < 4 or max(xs) - min(xs) < WAVE_MIN_AMPLITUDE:
            return False
        reversals = 0
        prev_dir = 0
        for a, b in itertools.pairwise(xs):
            d = b - a
            if abs(d) < 0.02:
                continue
            direction = 1 if d > 0 else -1
            if prev_dir and direction != prev_dir:
                reversals += 1
            prev_dir = direction
        return reversals >= WAVE_MIN_REVERSALS


# --- download list: SIRF list, download Teji GO ke bina nahi -----------

@dataclass(frozen=True)
class DownloadItem:
    name: str
    purpose: str
    license: str
    size_mb: float
    downloaded: bool = field(default=False, init=False)
    needs_teji_go: bool = field(default=True, init=False)


# Sizes 2026-12-18 web check: PyPI mediapipe 1.4.0 win_amd64 wheel
# 34.7 MB; gesture_recognizer.task float16 ~8.0 MB (8,373,440 bytes
# ek source me); pose_landmarker_lite.task 5,777,746 bytes ~5.5 MB.
# License teeno Apache-2.0 (MediaPipe SDK + model cards). Optional
# alternatives list me nahi: hand_landmarker.task ~7.5 MB (gesture
# bundle me landmarks pehle se hain), pose full ~9.0 MB, pose heavy
# ~29.2 MB — heavy CPU budget ke khilaf hai, excluded.
MEDIAPIPE_DOWNLOAD_LIST = (
    DownloadItem(
        name="mediapipe (pip wheel, win_amd64)",
        purpose="MediaPipe Tasks runtime (PC Python)",
        license="Apache-2.0", size_mb=34.7),
    DownloadItem(
        name="gesture_recognizer.task",
        purpose="hand landmarks + open_palm/fist/pointing labels",
        license="Apache-2.0", size_mb=8.0),
    DownloadItem(
        name="pose_landmarker_lite.task",
        purpose="33 body landmarks: body_presence + hand_raise shoulder line",
        license="Apache-2.0", size_mb=5.5),
)
