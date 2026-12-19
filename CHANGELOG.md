# Changelog — ORA Dot

PR-numbered history lives here so the README stays evergreen.
Newest first.

## 17–18 Dec 2026

Merged through **PR #387** (0 open at audit). Highlights, newest first:

- **Vision gap fix (#387)** — OCR vision existed all along; the gap
  checker was looking at a filtered skill list and cried "missing".
  Now every bot carries the vision skill and the gate sees the full
  registry. A failed forge also reports failed — no more fake
  "queued, 5%".
- **Fix-bot popup draggable (#386)** — grab the header, move it
  anywhere with mouse or touch; it clamps inside the screen. X and
  minimize stay separate clicks.
- **File-truth chain (#385)** — a save claim needs exact-path disk
  proof (write → read back → bytes). One card can never prove another
  file. Reading a missing file says so cleanly.
- **Autonomy unified (#384)** — there were two autonomy switches and
  only one was ON, so cards kept appearing in AUTO. One switch now
  drives both. Save-offer footer is off in AUTO.
- **Shell `;` chains (#383)** — `py -3 --version; node --version`
  runs as a chain, quoted semicolons untouched.
- **GitHub create-repo (#382)** — Dot can create a new private repo
  under your org; the approval card is mandatory in every mode, and
  a 403 fails closed instead of claiming success.
- **Banner + bear (#381)** — success banner is chat-width and short;
  the walking bear is slower on desktop, unchanged on mobile.
- **Fix-bot real progress (#380)** — stage 1/3 → 2/3 → 3/3 with a
  measured percent from real backend state. No fake percent.
- **False payment refusal fixed (#379)** — talking *about* payment
  or pricing no longer blocks building; only an actual payment
  action hits the approval gate.
- **Mobile link stability (#378)** — restart page self-checks and
  reopens when the server returns; any health reply means alive.
- **Bear, retry, fork (#377)** — bear walks on the input line, retry
  button on your message, fork toggle removed.
- **Voice + vision V0–V10 (#362–#376)** — echo/barge handling, wake
  words ("hey dot", never bare "dot"), STT quality, affect layer,
  TTS presets, choreography, speaker ID, body signals, voice task
  loop, soak harness. WIRED and test-proven in fixtures; the real
  mic/screen test is still the owner's (see Honest limits).
- **STT auto-language (#365)** — no pinned language; detect, then
  transcribe, segment by segment, with name bias and a repair
  question instead of guessing.
- **Header/model/mobile cleanups (#357–#361)** — compact header,
  online light by Chat, model settings in one place, transparent
  logo, one-line mobile header.
- **Sentinel first draft PR (#356)** — the self-fix loop produced a
  real draft PR from a real error. See Sentinel in the README.
- **Second window (#353)**, **connection state machine (#352)**,
  **English UI (#351)**.
- **Autonomy pack (#334–#345)** — AUTO/SEMI/SUPERVISED modes, save/
  merge/deploy lanes, digest of what Dot did on its own, kill switch.
