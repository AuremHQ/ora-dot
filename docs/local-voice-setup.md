# Local voice engines — PC setup + test plan (lane E, Nov 26)

> v2 items 2.1 / 2.2 / 2.7 / 2.13 / 2.14 / 9.3. STT via
> faster-whisper (`small`) / whisper.cpp, TTS via Piper. Everything
> runs ON the PC — audio never leaves it. There is no network call
> in the audio path (`test_local_voice.py::test_no_network_in_audio_path`
> proves it by grep).

## Why these engines (spike evidence, Nov 23)

- **STT: faster-whisper `small` first.** Spike bench: whisper small
  got 9/11 clips' content right vs Nemotron 3.5's 8/11, and whisper
  always outputs Roman script + digits (Nemotron outputs Devanagari
  even for English speech, numbers as words, and its streaming mode
  drops one-word utterances). whisper.cpp is the fallback (same
  `small` model, `ggml-small.bin` 487,601,967 B already on the PC).
- **TTS: Piper first.** The spike's three TTS engines ALL failed on
  the PC (Magpie v2607 rejected by nemo-speech, Voxi deps missing,
  Kokoro's bit-perfect model crashes onnxruntime 1.24.4 natively) —
  Piper is the engine that can actually ship. Kokoro stays BLOCKED
  until Teji approves the onnxruntime repair (spike decision #2).
- **Hinglish:** STT auto-detects (whisper outputs Roman — the
  Hinglish script); TTS uses the Hindi Piper voice for Roman Hindi.
  **Punjabi:** STT maps pa-IN → whisper `pa`; TTS has NO Piper
  Punjabi voice, so read-aloud in Punjabi honestly refuses instead
  of silently speaking English.

## Install (on Teji's PC, PowerShell)

```powershell
# 1. Python packages (from the repo root — the installer does NOT
#    install these; they are PC-only, optional, lazily imported).
pip install -r requirements-voice.txt

# 2. Piper voices — download the .onnx AND the .onnx.json for each
#    voice into <data-dir>\voices\ (the installer data dir).
#    English:
#      en_US-lessac-medium.onnx (+ .onnx.json)
#    Hindi / Hinglish:
#      hi_IN-pratham-medium.onnx (+ .onnx.json)
#    Source: https://huggingface.co/rhasspy/piper-voices
#    (hi_IN-pratham-medium is CC BY-NC-SA 4.0.)
#
# 3. STT model — faster-whisper downloads `small` (~488 MB) on
#    first use. No separate step; needs internet once, then offline.
#
# 4. Check the pane: Voice → "Local voice engines" must show
#    STT installed (faster-whisper, cuda) and TTS installed (Piper
#    + the downloaded voices). If it says "Not installed", the
#    reason + fix are shown there — do not guess.
```

## Echo-cancel (2.13) — what was verified, what was not

- **The v2 list's "8–37 false turns" is REAL.** Re-read on the VM
  Nov 26 from `spike_selfconv_161440.json`: Dot's own speech
  triggered **8 / 37 / 28 false turns per 5 min** (NLMS AEC, gains
  0.3 / 0.6 / 1.0) and **8 false turns in 1 min** on the raw mic.
  The parent's "0 false alarms in 60 s" is a different measurement
  (the 20 s Dot-only AEC probe: 0/468 raw-mic VAD windows) — short
  bursts are gated by the mic array, continuous Dot speech is not.
- **No software AEC ships.** The spike proved NLMS AEC makes live
  echo LOUDER (−4 to −10 dB) and AEC3 has no Windows wheel.
  `EchoGuard` gates the mic by playback state instead: while Dot
  speaks, mic frames never reach STT (they go only to the energy
  gate for barge-in). Measured on the VM on synthetic Dot-only
  audio at the calibrated echo gain: **0 false turns in 5 min**
  (`GET /api/voice/echo`, `synthetic: true`).
- **PC test still owed (Teji at the mic):** play Dot's reply aloud
  for 5 min with the mic live and count turns Dot starts on its own
  speech. Target: 0. If any turn fires, that is a guard bug — file
  it with the reply text + timestamp, do not tune the gate quietly.

## PC test plan (after install)

1. **Engines:** Voice pane shows STT `faster-whisper / small / cuda`
   and TTS `Piper` with `en` + `hi` voices downloaded.
2. **Read aloud (local):** ask Dot something, "Speak with local
   voice" → Hindi/English reply spoken; audio plays from the PC.
   Kill the network (or unplug) and repeat — it must still work.
3. **PTT (local):** hold "Hold to talk (local)", say a question in
   Hinglish, release → transcript appears, message sent to Dot.
   Try Hindi (hi-IN) and Punjabi (pa-IN) ASR settings too.
4. **Graceful failure (2.12):** rename the voices dir, click "Speak
   with local voice" → plain error + install hint + the reply text
   stays readable + Retry works after restoring the dir.
5. **Echo (2.13):** 5-min Dot-speaking test above; target 0 false
   turns. Then interrupt mid-reply with "ruko" — Dot must stop
   (barge-in energy gate) and listen.
6. **Barge-in latency:** `GET /api/voice/barge-in` still reports
   onset → stop-issued < 200 ms on test audio (physical silence on
   the PC is a separate measurement — see voice.py).
7. **No-network proof:** with a packet capture or firewall log
   running, do steps 2–3 — no audio upload must appear. (The code
   has no network import in the audio path; this is the live check.)

## Open decisions for Teji

- **Kokoro:** repair/reinstall onnxruntime on the PC (spike
  decision #2) so Kokoro becomes a second TTS voice — or stay
  Piper-only?
- **Punjabi TTS voice:** none exists in Piper. Accept English/Hindi
  read-aloud for Punjabi replies, or fund/find a pa-IN voice?
- **Whisper model size:** `small` (~488 MB, spike winner). A `tiny`
  model would be faster on CPU but was not benched — switch only
  after a bench, not on a hunch.
