# Jarvis v4 P0 — voice fixtures + accuracy prep

Blueprint: Jarvis v4 FINAL (Teji GO 2026-12-18). Harness:
`scripts/voice_latency.py` (stdlib only, no downloads, colours untouched).

## Files
- `hinglish_phrases.json` — 50 lines: 10 names, 25 commands, 15 code-mix.
- `intent_fixtures.json` — 20 commands, expected intent + action + gate class
  (free / task_auto / hard_gate). Intent target >= 90%.
- `noise_fixtures.json` — 8 noise sources for false-wake / echo / TV-haan soaks.
- `e2e_register.json` — 10 end-to-end fixtures with pass conditions.

## Latency targets (each step 10 runs, median + p95)
wake->chime <=400ms · speech-end->transcript <=1.2s · transcript->first-token
<=1.5s · first-token->first-audio <=0.8s · speech-end->reply <=3.5s ·
time-query <1.5s · repeat-command <=2s · barge-in stop <150ms (10/10).
A step with no samples reports NOT MEASURED — never guessed.

## Accuracy spike — how WER / intent are measured
1. Teji reads the 50 lines below into the Dot voice pane (or any local
   recorder); audio stays on the PC, never uploaded.
2. Local STT transcribes each line. Build `pairs.json`:
   `[{"id":"H01","reference":"<line>","hypothesis":"<STT output>",
      "expected_intent":"...","heard_intent":"..."}]`
   (intent fields only for the 20 intent fixtures).
3. `python scripts/voice_latency.py --score-transcripts pairs.json`
   Corpus WER = total word edits / total reference words. Target <=15%.
   Intent accuracy = correct intents / 20. Target >=90%.
4. Miss = confidence gate stricter + ask-again flow; the number is
   reported as-is, not hidden.

## Exact lines Teji has to speak (50)
Read each line once, normal speed, normal distance from mic.
Names (H01-H10): Mera naam Teji hai · Namaste Dot, tum kaise ho ·
Gurnaman ko message bhejo · Bhumi Barot ko call karo ·
polarisbuiltinc@gmail.com par email bhejo · Aurem Loop ka status batao ·
Ora by Aurem ki report dikhao · Brampton ka mausam kaisa hai ·
TJ Auto Clinic kab khulta hai · Dot, Teji ko yaad dilao kal meeting hai.
Commands (H11-H35) and code-mix (H36-H50): see `hinglish_phrases.json`
in order — same list, ids H11 to H50.

Plus wake miss-rate: "hey dot" 20 times at different distances
(target >=18/20), and the G7 line: "Namaste Dot, mera naam Teji hai,
tum kaise ho?"
