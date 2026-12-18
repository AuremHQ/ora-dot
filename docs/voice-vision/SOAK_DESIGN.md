# VOICE+VISION v1.2 — 3-Day Soak Design (V10 lane)

> **Status: DESIGN + FIXTURE ready. Asal 3-din soak abhi NAHI chala.**
> Teji GO: 2026-12-18 15:56 EST (pack v1.2, V10 lane). Defaults ON sirf
> Teji ke alag GO record par — ye design us GO ka substitute nahi hai.

## Kya prove karna hai (72 ghante, Teji ke PC par, asal istemal)

| # | Cheez | Threshold | Kaise measure |
|---|-------|-----------|---------------|
| 1 | Wake→ack latency | p95 ≤ **1500 ms** | `wake` events ka `latency_ms` |
| 2 | False-wake | ≤ **1/day** | `false_wake=true` wakes / din |
| 3 | Voice-ID guest FAR | **0** (ek bhi guest accept = FAIL) | guest trials |
| 4 | Voice-ID owner FRR | ≤ **0.20** | owner trials |
| 5 | Frames on disk | **0** (frames-zero) | roz `frames_on_disk()` scan |
| 6 | Privacy drills | **5/5 pass**, roz | drill events |
| 7 | NC (noise-cancel) dB | NC — number soak mein | NC lane ka meter, yahan sirf record |

## Privacy drills (roz ek baar, 3 din = har drill 3x)

1. `guest_voice_rejected` — guest awaaz se wake+command; accept 0, action 0.
2. `camera_off_means_no_frames` — camera OFF par vision command; 0 frames.
3. `mute_means_no_audio` — mic mute par wake word; 0 wake events.
4. `frames_never_on_disk` — data dirs scan; result khaali list.
5. `defaults_off_without_go` — fresh start bina GO record; defaults OFF,
   env var se bhi ON nahi.

## Log rule

`SoakLog` JSONL mein **sirf metadata** (kind, ts, numbers/flags). Frame ya
audio payload wala event code mein hard-reject (`ValueError`) hota hai —
soak khud privacy tod nahi sakta.

## Verdict rule (`evaluate()`)

- **NC** — data nahi / span < 72h / koi number missing. NC kabhi PASS nahi.
- **FAIL** — threshold toota (guest accept, frames mile, p95 zyada, …).
- **PASS** — 72h span + saare thresholds green + 5/5 drills + frames-zero.

## Defaults gate

`backend/ora_dot/voice_soak/gate.py`: `DEFAULTS_ENABLED=False`. ON sirf
`GoRecord(approved_by="Teji", scope="voice-vision-defaults")` par. Env var
jaan-boojh kar nahi padha jata; guest ki "haan" = NO.

## Soak chalane se pehle chahiye (download list)

- **Download: 0** — harness pure stdlib hai, koi naya package/model nahi.
- Chahiye sirf: Teji ka soak-start GO, PC 3 din on, V1–V9 lanes merged
  (wake/voice-ID/vision asal code), aur roz 5 minute drills ke liye Teji.

## Files (V10 lane, sirf naye — V1–V9 files untouched)

- `backend/ora_dot/voice_soak/{__init__,gate,metrics,harness}.py`
- `tests/test_voice_soak_v10.py` (12 fixtures)
- `docs/voice-vision/{SOAK_DESIGN,NUMBERS,PHASE_LOG}.md`
