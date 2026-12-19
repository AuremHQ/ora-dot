<div align="center">

<img src="frontend/public/icon.svg" alt="ORA Dot teddy logo" width="140" />

# ORA Dot

### Your own AI workspace. On your own computer.

**It works for you — on its own when you say `AUTO`, asking first when you don't.**

Chat · Documents · Coding · Research · Files · Memory · Browser · Schedules

[![Local-First](https://img.shields.io/badge/local--first-100%25-2ea44f?style=for-the-badge)](#-quick-start)
[![Runs Offline](https://img.shields.io/badge/works%20offline-no%20cloud-0b7280?style=for-the-badge)](#-safety--full-power-with-gates)
[![Open Models](https://img.shields.io/badge/models-Ollama%20%2B%20open--source-8250df?style=for-the-badge)](#-pick-your-model)
[![Gated Autonomy](https://img.shields.io/badge/autonomy-gated%20%2B%20undo-d97706?style=for-the-badge)](#-autonomy--auto-when-you-say-so)
[![Self-Ability](https://img.shields.io/badge/self--ability-forges%20its%20own%20skills-be4a9d?style=for-the-badge)](#-self-ability)

**⭐ If Dot saved you an hour, star the repo. It costs you one click and means everything.**

</div>

---

## 🤔 What is ORA Dot?

A **local-first AI workspace** by [Aurem](https://auremcto.com) that lives on **your machine** — not in somebody's cloud.

You talk to it in plain words. It does the work: answers, writes documents, writes and fixes code, researches with cited sources, organizes files, remembers what matters, browses the web, and runs scheduled jobs.

It runs on **open-source models through Ollama**, so your conversations and data stay on your disk. Nothing leaves the PC — except when you ask for web research, or you connect a cloud model with your own key.

> ⭐ **Found this useful? Drop a star — it keeps a local, private AI workspace alive.**

---

## ✨ Why Dot is different

|  |  |
|---|---|
| 🏠 **Local-first** | FastAPI backend on your PC (loopback `:8898`), React + TypeScript UI, SQLite database. Your data, your disk. |
| 🧠 **Self-ability** | Missing a skill? Dot detects the gap, **forges the skill in its own codebase**, tests it, safety-checks it, finishes your task — and keeps it for next time. |
| 🔐 **Autonomy with gates** | `AUTO` runs shell + file work with no approval cards, every action logged and **Undoable**. Delete, saves, credentials and public actions **always ask first**. |
| 🛠️ **Sentinel self-fix** | Dot watches its own errors, sandboxes a fix, writes a failing test first, then opens a **draft PR**. Never an auto-merge. |
| 🤝 **Honest tool use** | Dot only claims a tool ran when it **actually ran**. Every answer carries a `ran / waiting / failed` summary + audit log. |
| ✅ **File truth** | *"Save ho gaya"* needs disk proof — write → read back → byte count. A missing file is a clean line, not a fake success. |
| 🗂️ **Memory you control** | The model can only **propose** memories. Nothing is remembered until you approve. See or delete every item. |
| 🌐 **Isolated browsers** | Each bot gets its own browser computer — own profile, cookies, downloads. One bot can never see another's. |

---

## 🚀 Quick Start

```bash
ollama pull qwen3:8b                          # fast starter model (or your pick)

# backend
cd backend && python -m uvicorn ora_dot.main:app --host 127.0.0.1 --port 8898

# frontend
cd frontend && npm install && npm run dev
```

Open http://127.0.0.1:8898 — or pair your phone from Settings → Connections → Devices.

---

## 🔐 Autonomy — AUTO when you say so, gates always

Three modes. You pick.

| Mode | Behaviour |
|---|---|
| **AUTO** | Shell commands and file writes run with no approval cards. Every auto action lands in Approvals history with Undo. Tasks finish instead of stopping card by card. |
| **SEMI / SUPERVISED** | Ask-first. Every change waits for your click. |
| **Kill switch** | Stops all autonomy instantly. A digest shows exactly what Dot did while you were away. |

**Hard gates — in every mode, no exceptions:**

> delete · save-note / save-document / remember · credential fill · public actions (including creating a repo)

💸 Money, public launches and blacklisted areas (auth, billing, secrets, migrations) are never autonomous.

---

## 🧠 Self-Ability — "ability nahi hai" is banned

It started from a real moment: an image was attached, and Dot said it had no image ability. That answer is now impossible by design.

| Stage | What happens |
|---|---|
| **Gap detection** | A refusal must carry a gap-check ID. "I can't" without checking is not allowed. |
| **Sandbox first** | New skills are proven in an isolated sandbox: dummy fail → fix → pass. |
| **Template + registry** | One template, one registry. Dependency whitelist, injection scan, duplicate check — bad skills are refused before they exist. |
| **Broker isolation** | Credentials are injected by a broker. The skill process never holds your token. |
| **Bounded forge loop** | Gap-lock, hard budget (25 calls / 15 min / 500 MB), 3 failures = 24h cooldown, your live turn always wins. |
| **Safety** | Injected instructions cannot trigger a forge. A broken or unsafe skill can never register. |
| **Code-diff approval** | Bigger changes show the exact diff in chat. No approval, no change. Not bypassable. |
| **Learning + quotas** | Your feedback is recorded. Disk stays bounded: 200 MB/skill, 5 GB global. |

---

## 🛠️ Sentinel — Dot catches its own errors

Sentinel watches Dot's own failures, classifies them (CODE / MEMORY / SKILL / MODEL), and only CODE failures enter the fix lane:

```
error → classify → sandbox → failing test → fix → passing test → draft PR → you merge
```

Detection is proven. The manual fix → draft PR chain is proven. The fully-automatic loop still needs the owner's switch + a repeated failure before it starts — and this README will not pretend otherwise.

---

## ⛓️ PROOFCHAIN — proof, not promises

Work is claimed done only with a proof chain: what ran → what it output → what was checked.

The Chain-First house rule applies to every feature:

> user ask → tool → dependencies → result on screen — every link verified, or it is not "done".

---

## 📱 On your phone

- 🔗 **Permanent link** — https://dot.auremcto.com (no changing addresses)
- 🎟️ **Pairing code** — QR or 8-character, 10-minute expiry, one use, shown on your PC screen only
- 📲 **Installable app** — add to home screen, installs as Ora with its own icon
- 🎙️ Mic, sticky "Generating" indicator, free scrolling, latest chat on open

---

## 🎛️ Pick your model

| Model | Use it for |
|---|---|
| **qwen3:8b** | ⚡ Fast daily driver — first reply in ~2–3 s. Best for everyday chat. |
| **Qwen4-35B-A3B** | 🏆 Best quality — slower (~10–40 s per reply), worth it for hard work. |

Local Ollama models. The list is yours to change in Settings.

🔒 **Model integrity pinning** — pin a trusted digest and Dot refuses to load it if the files ever change.

---

## 🔐 Safety — full power, with gates

| Layer | Rule |
|---|---|
| **Permissions** | Reading is free. Changing needs your click. Deleting needs two confirmations. |
| **Prompt injection** | File text and web pages reach the model wrapped in UNTRUSTED markers. A mutating call matching a hidden instruction is refused outright. |
| **Per-tool / per-site** | allow / ask / deny — set by you only. A website can never grant itself power. |
| **Credentials** | Typed by you into a secure card. Never pasted in chat, never shown to the model. |
| **Guardrails** | Spend cap defaults to zero until you set it. Goal runner, budget and heartbeat checks keep work bounded. |
| **Audit log** | Every tool call, browser action, skill run and approval is recorded. Always see exactly what Dot did. |
| **Watchdog** | Crash or close the window — the watchdog restarts Dot hidden and logs to `data/watchdog.log`. |

---

## 🧰 What's inside

🧩 **24-skill starter pack** — general assistant, casual chat, human talk, code explain/write/fix/review, test author, document summarize/draft/compare, public-web research, workspace plan, notes organize, files organize, spreadsheet analyze, schedule task, email assistant, calendar assistant, browser agent, multi-agent workflow, Astryx UI, vision assistant (OCR-first), and PROOFCHAIN.

Count is machine-checked against the skill registry — drift fails CI.

👥 **Multi-bot chat** — one window, many bots. Pick from the sidebar or type `@bot`. Shared context, per-message bot tag, old chats never vanish. Open a second window side by side.

🔗 **Claim-level citations** — a source card under each claim, a "Sourced" count, and a dashed "No sources" marker when there is none. Reopen the chat, citations come back.

📷 **Camera in chat** — live feed popup, capture attaches to your message, permission errors said plainly. Dot only sees the frame you send.

🎙️ **Voice** — wake words ("hey dot"), echo + barge-in handling, speaker ID, TTS presets, per-bot local Piper voices. A voice that isn't downloaded fails honestly, never silently swaps.

👁️ **Vision (0 GB)** — OCR runs on the built-in engine, no download. A scene model (VLM, ~6 GB) sits behind a download card — nothing big downloads without your GO.

🔌 **Connectors** — Gmail + Google Calendar with your own Google sign-in. Dot never sees your password; tokens stay vault-encrypted. Sends and creates are approval-gated.

🧰 **Audited tools** — shell (`;` chains, quoted text untouched), files with write-verify readback, memory, documents, notes, GitHub (list / get / scan / create private repo behind a card), and the browser set. Browser bounds: public http(s) only, no credential fields, no checkout clicks, downloads land only in that bot's folder.

📦 **Team playbooks** — export your whole setup (bots, skills, automations) as one Markdown file. Import previews everything and applies only on your click. No secret ever travels in the file.

👤 **Multi-user (walled)** — invite/login with argon2, per-user data wall, member prompt wall, encrypted backup, owner bootstrap, leak-proof tests. One user never sees another's data.

🔁 **MCP foundation** — Model Context Protocol support merged. Send-capable tools stay disabled until separately approved.

---

## 🏗️ How it's built

| Layer | Choice |
|---|---|
| Backend | Python · FastAPI + Uvicorn · loopback `:8898` |
| Frontend | React · TypeScript · Vite |
| Database | SQLite (WAL mode, migrations) |
| Models | Ollama first · OpenAI-compatible local endpoints supported |
| Live updates | SSE + snapshot recovery |
| Packaging | Windows installer first (`ORADotSetup.exe`), Linux next |

Code writes go through draft PRs. Dot proposes, tests prove, you approve the merge. That rule applies to Dot's own self-forged skills too.

### By the numbers

| Skills | Seed bots | Backend modules | Backend tests | Frontend tests |
|---|---|---|---|---|
| 24 | 4 | 163 | 281 | 80 |

4 seed bots — Dot, Coder, Researcher, Support. Add your own.

---

## ⚠️ Honest limits

Dot ships with a gap ledger, and it is published, not hidden.

| Status | Item |
|---|---|
| ✅ **Proven** | 9 / 12 gap-ledger items · persistence + search honesty (4/4) · file truth · citations · audit + Undo · multi-user leak tests |
| 🔌 **Wired, not PROVEN in the owner's hands** | Voice + vision pack — fixture tests pass; the real mic / camera / screen test is pending |
| 🚧 **Owner-GO required** | Scene-vision model (~6 GB) not downloaded · camera/body models not downloaded · fully-automatic Sentinel loop · multi-user public launch · F6 (highest-autonomy tier) |
| 🧪 **Not yet verified** | Installer compiles but has not run on a real second PC · it is unsigned, so SmartScreen will warn · CI is not claimed green — local suites are the current proof |
| 📵 **Not built** | Phone access is chat + pairing only. Reading phone apps / notifications / data does not exist yet. |

---

## ⭐ Star ORA Dot

Dot is a local-first workspace that builds the skills it was missing, proves its own work, and tells you honestly when it hasn't.

If that's the kind of AI tooling you want in the world — star it. It costs one click, and it's the difference between a project people find and a project people miss.

### ⭐ Star it. Run it local. Trust it — but check the ledger.

**ORA Dot by Aurem** — local-first, autonomous when you say AUTO, gated where it matters, and it learns the skills it was missing.

[Ora by Aurem](https://auremcto.com) · [llms.txt](https://auremcto.com/llms.txt) · [llms-full.txt](https://auremcto.com/llms-full.txt) · [docs/schema.jsonld](https://auremcto.com/docs/schema.jsonld)

*Aurem is a trademark application, pending (CIPO 2492318), not a registered trademark.*
