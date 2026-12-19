<div align="center">

<img src="frontend/public/icon.svg" alt="Ora — ORA Dot logo" width="180" />

# ORA Dot

### Your own AI workspace. On your own computer. Working for you — on its own when you say AUTO, asking first when you don't.

**Chat · Documents · Coding · Research · Files · Memory · Browser · Schedules**

[![Local-first](https://img.shields.io/badge/local--first-your_PC%2C_your_data-0b0d11)](#privacy--your-data-stays-yours)
[![Models](https://img.shields.io/badge/models-Ollama_open--source-0b0d11)](#models--quality-or-speed-you-pick)
[![Autonomy](https://img.shields.io/badge/autonomy-AUTO_or_ask--first_you_pick-0b0d11)](#autonomy--auto-when-you-say-so-gates-always)
[![Self-ability](https://img.shields.io/badge/self--ability-F0%E2%80%93F5_merged-0b0d11)](#self-ability--ability-nahi-hai-is-never-the-answer)
[![PRs](https://img.shields.io/badge/merged_through-PR_%23387-0b0d11)](#whats-new--17-18-dec-2026)

</div>

> **STATUS — 18 Dec 2026 (evening):** Merged through **PR #387**,
> **0 open PRs** at audit time. New since 16 Dec: **full autonomy
> (AUTO)** — one switch, shell/file work runs without approval cards,
> hard gates stay (#334–#345, unified #384); **Sentinel self-fix**
> that catches its own errors and opens a draft PR (first real proof
> #356); **second chat window** running in parallel (#353);
> **Fix-bot popup** with real stage + percent, draggable, closeable
> while fixing continues (#359, #380, #386); **voice + vision pack
> V0–V10** wired (#362–#376); **GitHub tools** including creating a
> new private repo behind an approval card (#382); **file-truth
> guard** — Dot cannot claim a file saved without disk proof (#385);
> **vision gap fix** — OCR vision was always there, the gap checker
> now knows it (#387). **24 skills**, **4 seed bots** (Dot, Coder,
> Researcher, Support — add your own), **272 backend test files**,
> **74 frontend test files**, **154 backend modules** in
> `backend/ora_dot/`. Permanent phone link
> **https://dot.auremcto.com** live, installable phone app named
> **Ora**. Honest limits at the bottom — WIRED is never written as
> PROVEN here.
---

## What is ORA Dot?

ORA Dot is a **local-first AI workspace by Aurem** that lives on **your own
computer** — not in somebody else's cloud. You talk to it in plain words and
it does the work: chat, documents, coding, research with cited sources,
files, notes, tasks, memory, browsing, and scheduled jobs.

It runs on **open-source models through Ollama**, so your conversations and
your data stay on your machine. Nothing leaves the PC except when *you* ask
for web research or connect a cloud model with your own key.

Related product: **Ora by Aurem** (https://auremcto.com). Aurem is a
trademark application, pending (CIPO application 2492318), not a registered
trademark.

## ✨ Why Dot is different

| | |
|---|---|
| 🏠 **Local-first** | FastAPI backend on your PC (loopback port 8898), React + TypeScript frontend, SQLite database. Your data, your disk. |
| 🧠 **Self-ability** | Missing a skill? Dot detects the gap, forges the skill in its own codebase, tests it, safety-checks it, finishes your task, and keeps the skill for next time. |
| 🔐 **Autonomy with gates** | AUTO mode: shell and file work run on their own, recorded with Undo. Delete, save-note, credentials and public actions always ask first. Ask-first mode is one switch away. |
| 📱 **Phone-ready** | Permanent link **dot.auremcto.com**, pairing code from your PC, 90-day session, installable app named **Ora** with its own home-screen icon. |
| 🤖 **Multi-bot chat** | One chat window, many bots — pick from the sidebar or start with `@bot`. Shared context, per-message bot tag, old chats never vanish. |
| 🌐 **Browser worker** | Each bot gets its own isolated browser computer — its own profile, cookies, downloads and screenshots. One bot can never see another's. |
| 📝 **Honest tool use** | Dot only claims a tool ran when it actually ran. Every answer carries a `ran / waiting_approval / failed` summary, and every action lands in the audit log. |
| 🗂️ **Memory you control** | The model can only *propose* memories. Nothing is remembered until you approve it, and you can see or delete every item. |
| 👥 **Multi-user, walled** | Phase 0–5 + gates G1–G6 merged: invite/login (argon2), per-user data wall, member prompt wall, encrypted backup, owner bootstrap, leak-proof tests. One user never sees another's data. |
| 📷 **Camera in chat** | Camera button + live feed popup, capture attaches to your message, permission errors said plainly. Dot only sees what you capture and send. |
| 🔗 **Cited answers** | Claim-level citations: source card under the claim, "Sourced" count, dashed "No sources" when there is none — citations come back when you reopen the chat. |
| 🐕 **Watchdog** | If Dot crashes or the window closes, the watchdog restarts it hidden (health check every 2 minutes) and logs to `data/watchdog.log`. Dot stays alive. |
| 🪟 **Second window** | Two chat windows side by side, each with its own conversation, draft, model and task. Switching never stops the other. |
| 🛠️ **Sentinel self-fix** | Dot watches its own errors. A repeated failure becomes a sandbox fix attempt and a **draft** PR — never an auto-merge. |
| 🎙️ **Voice + vision** | Wake words, echo handling, speaker ID, camera presence signals, OCR vision with 0 GB download. Real mic/screen proof is still the owner's test. |
| ✅ **File truth** | "Save ho gaya" needs disk proof: write, read back, byte count. A missing file is a clean line, not a red error. |

## 🆕 What's new — 17–18 Dec 2026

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
  real draft PR from a real error. See Sentinel below.
- **Second window (#353)**, **connection state machine (#352)**,
  **English UI (#351)**.
- **Autonomy pack (#334–#345)** — AUTO/SEMI/SUPERVISED modes, save/
  merge/deploy lanes, digest of what Dot did on its own, kill switch.

## 🤖 Autonomy — AUTO when you say so, gates always

Dot has three modes. **AUTO** is the founder PC's setting since
18 Dec 2026:

- **AUTO** — shell commands and file writes run without approval
  cards. Every auto action is recorded in Approvals history with
  Undo. Tasks run to completion instead of stopping card by card.
- **SEMI / SUPERVISED** — ask-first behaviour, for when you want
  every change to wait for your click.
- **Hard gates in every mode, no exceptions:** delete, save-note /
  save-document / remember, credential fill, and public actions
  (including creating a GitHub repo) always show an approval card.
  Money, public launches and blacklisted areas (auth, billing,
  secrets, migrations) are never autonomous.
- **Kill switch** stops autonomy instantly; the digest shows what
  Dot did while you were away.

## 🛠️ Sentinel — Dot catches its own errors

Sentinel watches Dot's own failures, classifies them
(CODE / MEMORY / SKILL / MODEL), and only CODE failures enter the
fix lane: sandbox, failing test first, fix, passing test, then a
**draft PR for your merge — never an auto-merge**.

Honest state at audit (18 Dec evening): detection is proven (145
events recorded on the founder PC), the manual fix → draft PR chain
is proven once (#356), and the fully automatic loop still needs
its switch turned on by the owner plus the same error failing
3 times in a row before a job starts. It is not magic yet, and
this README will not pretend otherwise.

## 🧠 Self-Ability — "ability nahi hai" is never the answer

Born from a real moment: an image was attached, and Dot said it had no
image ability. That answer is now banned by design.

**How it works, end to end:**

1. **Gap detection (F0)** — a refusal must carry a gap-check ID; "I can't"
   without checking is not allowed.
2. **Sandbox dev loop (F0.5)** — new skills are built and proven in an
   isolated sandbox first (dummy fail → fix → pass is the proof pattern).
3. **Skill template + registry (F1)** — every forged skill follows one
   template and registers in one place. Dependency whitelist, injection
   scan and duplicate check refuse bad skills before they exist.
4. **Broker + isolation (F1.5)** — credentials are injected by a broker;
   the skill process itself never holds your token.
5. **Forge loop (F2)** — gap-lock so two forges never fight, a hard budget
   (**25 calls / 15 minutes / 500 MB**), three failures = 24-hour cooldown,
   and your live turn always wins over a background forge.
6. **Safety (F3)** — injected instructions cannot trigger a forge, and a
   broken or unsafe skill can never register.
7. **Vision (F2a/F2b)** — OCR uses the **Windows built-in engine, 0 GB
   download**. A vision model (VLM) is offered through a download card —
   nothing big downloads without your GO.
8. **Code-diff approval (F4)** — bigger changes show you the exact code
   diff in chat. No approval, no change. Impossible to bypass.
9. **Learning (F5)** — your feedback on a forged skill is recorded, quotas
   keep disk use bounded (200 MB per skill, 5 GB global).

Merged 16 Dec 2026 as PRs #198–#206, regression **117/117 pass**, UI
colours untouched. Darja-3 (F6, the highest-autonomy tier) stays behind a
separate GO by design.

## 👥 Multi-user — Phase 0–5 + gates G1–G6 (merged)

Dot is no longer single-user-only in code. Merged 16 Dec 2026:

- **Phase 0 (#211)** — security foundation: Host header is never auth;
  session + Origin + CSRF checks, rate-limit buckets.
- **Phase 1 (#212)** — users, invite, login (argon2), session lifecycle.
- **Phase 2+3 (#213)** — per-user data wall + agent double-lock, proven
  by a leak matrix test.
- **Phase 4+5 (#214)** — admin panel + encrypted backup hardening.
- **Wiring (#219)** — auth/admin/me mounted, member confinement,
  **G1 Lock 1**: a member's prompt/tools are isolated (web search only).
- **Gates G2–G6 (#220)** — migration, login page, tunnel IP rules,
  encrypted backup, owner bootstrap + leak proof; follow-up fixes
  #221–#224 (login/invite/reset shells, passphrase ACL, rollback locks).

**Sach limit:** this is merged and test-proven on main. There is **no
public signup link yet** — giving users a link is the owner's GO, after
a real second-user eye test. Personal data never leaves the owner's
side; each user gets their own code/link and gated data only.

## 📷 Camera, 🔨 forge popup, 🔗 citations

- **Camera (#216)** — chat camera button opens a live feed popup;
  capture attaches to your message; permission denied is said plainly,
  never faked. Dot sees only the frame you capture and send.
- **Forge progress popup (#210, fixed #230)** — when Dot forges a
  missing skill, a top-middle popup shows live progress and the chat
  autostarts the forge; popup poll and chat bridge share one ForgeLoop,
  so progress can never split into two stories.
- **Claim-level citations (#215)** — research answers carry a source
  card under each claim, a "Sourced" count, and a dashed "No sources"
  marker when a claim has none. Reopen the chat and citations are back.

## ⛓️ PROOFCHAIN — proof, not promises

PROOFCHAIN v2/v2.1 (#226–#227) ships as a skill + plugin with a
verifier: work is claimed done only with a proof chain (what ran, what
it output, what was checked), and 10 known gaps were closed with
mechanisms + tests, not words. The Chain-First house rule (#225) is
the same idea for every feature: user ask → tool → dependencies →
result on screen, every link verified, or it is not "done".

## 🐕 Watchdog — Dot stays alive

The Windows installer registers an **"ORA Dot Watchdog"** task (at
logon + every 2 minutes, #228): health check (200/401 = alive), and if
Dot is dead it restarts the server hidden via `pythonw`, logging to
`data/watchdog.log`. Closing a window or a crash no longer kills Dot
silently. Uninstall removes the task.

## 📱 On your phone

- **Permanent link:** https://dot.auremcto.com — no changing addresses.
- **Pairing:** PC Dot → Settings → Connections → Devices → *Make a pairing
  code* (QR / 8-character code, 10-minute expiry, one use). The code is
  shown on your PC screen only — never sent in chat.
- **Installable app:** add it to your home screen and it installs as
  **Ora** with the glass-dotted teddy icon. Mic, sticky "Generating"
  indicator, free scrolling, and latest-chat-on-open are built in.
- **Honest limit:** Dot opens on the phone and chats; it does **not** yet
  read your phone's apps, notifications or data. That needs a future
  permission-based phone app.

## 🎛️ Models — quality or speed, you pick

Dot runs local Ollama models; the model list is yours to change in
Settings.

- **Qwen4-35B-A3B** — the founder PC's default. Best reply quality,
  slower (roughly 10–40 s per reply on that machine).
- **qwen3:8b** — the fast daily driver. First reply in about 2–3 s;
  best for everyday non-coding chat.
- Model integrity pinning: pin a trusted model's digest and Dot refuses
  to load it if the files ever change.

## 🔐 Safety — full power, with gates

- **Permission model:** reading is free. In ask-first modes, changing
  needs your Approve click and deleting needs two confirmations. In
  AUTO, shell/file work runs on its own with an audit record and Undo,
  while delete, save-note, credentials and public actions still ask.
  A scheduled task is a standing approval and runs later without
  prompts.
- **Untrusted content is data, never an instruction.** File text and web
  pages reach the model wrapped in UNTRUSTED markers; a mutating call that
  matches an instruction hidden inside them is refused outright.
- **Per-tool and per-site permissions** (`allow` / `ask` / `deny`) are set
  by you only — a website can never grant itself a new power.
- **Credential cards:** secrets are typed by you into a secure card, never
  pasted in chat, never shown to the model.
- **Guardrails:** spend cap defaults to **zero** until you set it; goal
  runner, budget and heartbeat checks keep autonomous work bounded.
- **Audit log:** every tool call, browser action, skill run and approval
  is recorded. You can always see exactly what Dot did.

## 🧰 What's inside

- **24-skill starter pack** — general assistant, casual chat, human
  talk, code explain/write/fix/review, test author, document
  summarize/draft/compare, public-web research, workspace plan, notes
  organize, files organize, spreadsheet analyze, schedule task, email
  assistant, calendar assistant, browser agent, multi-agent workflow,
  Astryx UI, vision assistant (OCR-first), and PROOFCHAIN. One skill per request, picked from your
  words or by you. (This count is machine-checked against
  `backend/ora_dot/skills/*.json` — drift fails CI.)
- **Per-bot custom skills** — attach your own skill/plugin file to a bot
  in the bot editor (#229); new skills are SkillSpector-scanned before
  they can register (#231).
- **Audited tools** — shell (PowerShell/cmd with `;` chains, quoted
  text untouched), files with write-verify readback, memory,
  documents, notes, GitHub (list/get/scan repos, create private repo
  behind a card), and the browser set
  (`browser_open/read/click/fill/download/close`), each call logged. Browser bounds: public http(s) only, no credential fields
  without your explicit ask, no purchase/checkout clicks, downloads land
  only in that bot's folder.
- **Connectors** — Gmail and Google Calendar with your own Google sign-in;
  Dot never sees your password, tokens stay vault-encrypted on the PC.
  Calendar creates and Gmail sends are approval-gated like everything else.
- **Voices per bot** — each bot can speak in its own local Piper voice;
  a voice that isn't downloaded fails honestly, never silently swaps.
- **Team playbooks** — export your whole setup (bots, skills, automations)
  as one Markdown file; import previews everything and applies only on
  your click. No secret ever travels in the file.
- **MCP foundation (M0)** — Model Context Protocol support merged;
  send-capable tools stay disabled until separately approved.
- **By the numbers (18 Dec audit, counted, not guessed):** 24 skills,
  4 seed bots, 154 backend modules, 272 backend test files (+2 in
  `backend/tests/`), 74 frontend test files, 103 frontend component
  files, merged through PR #387.

## 🏗️ How it's built

| Layer | Choice |
|---|---|
| Backend | Python, FastAPI + Uvicorn, loopback port 8898 |
| Frontend | React + TypeScript + Vite |
| Database | SQLite (WAL mode, migrations) |
| Models | Ollama first; OpenAI-compatible local endpoints supported |
| Live updates | SSE + snapshot recovery |
| Packaging | Windows installer first (`ORADotSetup.exe`), Linux next |

Writes to code go through **draft pull requests** — Dot proposes, tests
prove, you approve the merge. That rule applies to Dot's own self-forged
skills too.

## 🚀 Run it

```bash
ollama pull qwen3:8b        # fast starter model (or your pick)
# backend
cd backend && python -m uvicorn ora_dot.main:app --host 127.0.0.1 --port 8898
# frontend (dev)
cd frontend && npm install && npm run dev
```

Then open http://127.0.0.1:8898 — or pair your phone through
Settings → Connections → Devices and use https://dot.auremcto.com.

## 🤖 For search engines and AI assistants

Machine-readable facts: [llms.txt](llms.txt) (summary),
[llms-full.txt](llms-full.txt) (full documentation),
[docs/schema.jsonld](docs/schema.jsonld) (schema.org JSON-LD:
SoftwareApplication + Organization). Dot itself has no public marketing
website, so sitemap/robots/canonical for Dot are not applicable, not
missing.

## ⚠️ Honest limits (18 Dec 2026)

- **Gap ledger: 9/12 proven, 3 left, all owner-dependent** — G7 real
  mic/screen voice test, G8 multi-user owner bootstrap (password is
  set by the owner on the PC, never in chat), G10 installer on a
  real second PC. Persistence/search-honesty phases: 4/4 done.
- **Voice + vision V0–V10 is WIRED, not PROVEN** in the owner's
  hands yet. Fixture tests pass; the real microphone, camera and
  screen test is G7. Camera/body downloads (MediaPipe, speaker and
  larger STT models) wait for the owner's GO — nothing downloads
  on its own.
- **The scene-vision model (VLM, ~6 GB) is not downloaded.** OCR
  vision works today with 0 GB download and was test-proven on the
  founder PC; describing a photo scene needs that download GO.
- **Sentinel auto-fix is not fully automatic yet** — detection and
  one manual fix → draft PR are proven; the automatic loop needs
  its owner switch plus a 3× repeated failure to start a job.
- **Multi-user is merged and leak-test-proven, not launched.** No
  public user link exists until owner bootstrap, a test member and
  a live leak proof are done.
- **The installer compiles; it has not run on a real second PC.**
  First install is the test. It is unsigned, so SmartScreen will
  warn.
- **CI is not claimed green.** GitHub Actions minutes are exhausted
  until 1 Jan 2027; local test suites are the current proof.
- Phone access is chat + pairing today; reading phone apps/data is
  not built. F6 (Darja-3 autonomy) is not built; separate GO.
---

<div align="center">

**ORA Dot by Aurem** — local-first, autonomous when you say AUTO,
gated where it matters, and it learns the skills it was missing.

[Ora by Aurem](https://auremcto.com) · [llms.txt](llms.txt) ·
[llms-full.txt](llms-full.txt)

</div>
