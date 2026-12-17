<div align="center">

<img src="frontend/public/icon.svg" alt="Ora — ORA Dot logo" width="180" />

# ORA Dot

### Your own AI workspace. On your own computer. Working for you — never without your say-so.

**Chat · Documents · Coding · Research · Files · Memory · Browser · Schedules**

[![Local-first](https://img.shields.io/badge/local--first-your_PC%2C_your_data-0b0d11)](#privacy--your-data-stays-yours)
[![Models](https://img.shields.io/badge/models-Ollama_open--source-0b0d11)](#models--quality-or-speed-you-pick)
[![Approval gates](https://img.shields.io/badge/every_change-your_approval_first-0b0d11)](#safety--full-power-with-gates)
[![Self-ability](https://img.shields.io/badge/self--ability-F0%E2%80%93F5_merged-0b0d11)](#self-ability--ability-nahi-hai-is-never-the-answer)

</div>

> **STATUS — 16 Dec 2026 (late):** Self-Ability **F0–F5 merged**,
> **multi-user Phase 0–5 + gates G1–G6 merged** (#211–#224), **camera
> popup** (#216), **forge progress popup** (#210, fixed #230),
> **claim-level citations** (#215), **PROOFCHAIN v2.1** (#226–#227),
> **watchdog auto-restart** (#228), per-bot custom skills (#229) and
> SkillSpector scan (#231), GitHub repo scan (#233),
> capability-routing fixes (#235), vision tool OCR-first (#239) and
> vault token-save fixes (#237–#241) — all on main. **24 skills** ship in
> `backend/ora_dot/skills/` (count guarded by a drift test: README
> number ≠ code count = CI FAIL). Permanent phone link
> **https://dot.auremcto.com** live, installable phone app named **Ora**.
> Honest limits are listed at the bottom — nothing here is claimed
> beyond what was verified.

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
| 🔐 **Approval gates** | Full PC power — but every change waits for your Approve click. Delete asks **twice**. Dot never acts on its own. |
| 📱 **Phone-ready** | Permanent link **dot.auremcto.com**, pairing code from your PC, 90-day session, installable app named **Ora** with its own home-screen icon. |
| 🤖 **Multi-bot chat** | One chat window, many bots — pick from the sidebar or start with `@bot`. Shared context, per-message bot tag, old chats never vanish. |
| 🌐 **Browser worker** | Each bot gets its own isolated browser computer — its own profile, cookies, downloads and screenshots. One bot can never see another's. |
| 📝 **Honest tool use** | Dot only claims a tool ran when it actually ran. Every answer carries a `ran / waiting_approval / failed` summary, and every action lands in the audit log. |
| 🗂️ **Memory you control** | The model can only *propose* memories. Nothing is remembered until you approve it, and you can see or delete every item. |
| 👥 **Multi-user, walled** | Phase 0–5 + gates G1–G6 merged: invite/login (argon2), per-user data wall, member prompt wall, encrypted backup, owner bootstrap, leak-proof tests. One user never sees another's data. |
| 📷 **Camera in chat** | Camera button + live feed popup, capture attaches to your message, permission errors said plainly. Dot only sees what you capture and send. |
| 🔗 **Cited answers** | Claim-level citations: source card under the claim, "Sourced" count, dashed "No sources" when there is none — citations come back when you reopen the chat. |
| 🐕 **Watchdog** | If Dot crashes or the window closes, the watchdog restarts it hidden (health check every 2 minutes) and logs to `data/watchdog.log`. Dot stays alive. |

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

- **Permission model v2:** no autonomous action; reading is free, changing
  needs your Approve click, deleting needs two confirmations. A scheduled
  task is a standing approval and runs later without prompts.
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
- **Audited tools** — shell, files, memory, documents, notes, and the
  browser set (`browser_open/read/click/fill/download/close`), each call
  logged. Browser bounds: public http(s) only, no credential fields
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
  read-only GitHub is the next step, send-capable tools stay disabled
  until separately approved.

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

## ⚠️ Honest limits (16 Dec 2026)

- Self-Ability F0–F5 is merged and test-proven (117/117); real-model
  forge, real Windows OCR and screen eye-checks are the next proof step
  after PC deploy. CI status is **not** claimed green.
- The vision model (VLM, ~6 GB) is **not** downloaded — the card is
  ready, the download waits for the owner's GO. OCR needs no download.
- F6 (Darja-3 autonomy) is not built; it needs a separate GO.
- The installer has not yet run on a real second PC — first install is
  the test.
- Phone access is chat + pairing today; phone data/app access is not
  built yet.
- Multi-user Phase 0–5 + gates G1–G6 are merged and leak-test-proven,
  but there is no public user link yet — that waits for the owner's GO
  and a real second-user eye test. Do not read "merged" as "launched".
- Camera, forge popup, citations, PROOFCHAIN and watchdog are merged
  on main; the final proof is the owner's eye-check on the real PC and
  phone after deploy.

---

<div align="center">

**ORA Dot by Aurem** — local-first, approval-gated, and it learns the
skills it was missing.

[Ora by Aurem](https://auremcto.com) · [llms.txt](llms.txt) ·
[llms-full.txt](llms-full.txt)

</div>
