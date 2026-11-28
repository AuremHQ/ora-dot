# Scheduler extras — Windows PC test plan (v2 lane J)

> **Why this file exists:** the Windows half of lane J (item 7.3 — fire
> with the app closed / PC asleep) cannot run on the Linux VM. The VM
> proves the XML, the trigger mapping, the sync logic and the headless
> runner by unit test (55 tests in `tests/test_scheduler_v2.py`). This
> file is the checklist that proves it on Teji's real Windows PC.
> Nothing here needs a Linux change — run it after the lane's PR
> merges and the PC has the new build.

## 0. Setup

- PC on the new build (PR `fix/dot-v2-scheduler-2026-11-26` merged).
- Dot running once from `run.sh` / the installer, Ollama up with
  `qwen3:8b` pulled.
- PowerShell: wake timers must be allowed, or the wake tests will
  fail for a Windows reason, not a Dot reason. Check once:
  `powercfg /waketimers` — and in Power Options → Sleep → "Allow
  wake timers" → Enable (plugged in AND on battery, or the laptop
  will not wake off-charger).

## 1. App open — the basics (no Windows needed, but confirm on PC)

1. Scheduled Tasks pane shows the new form: kind dropdown has
   "Every day", "Every week", "On a cron schedule", "Every …
   minutes".
2. Add a weekly task (e.g. Monday 09:00) and a cron task
   (`0 9 * * 1-5`). Both save, both show the right "Every …" line.
3. Type "remind me tomorrow at 9 to call Alex" in the plain-words
   box → a task appears, kind "once", tomorrow 09:00, instruction
   "Remind me: call Alex".
4. Type "hello there" in the plain-words box → a plain error naming
   what it did not understand, with examples. No task is created.
5. "Set up morning briefing" (weekdays, 08:00) → one task appears,
   "Morning briefing · weekdays at 08:00". Pressing it again does
   NOT create a second one.

## 2. Drafts — the 7.10 proof on a real PC

1. Add a task whose job would publish, e.g. instruction: "Post the
   update to the Aurem Loop Facebook page" (or any browser post).
2. Press "Run now". Wait for it to finish.
3. **The post must NOT appear on the page.** The browser must not
   even have clicked.
4. A draft appears under "Drafts to review" with the run's reply and
   a "Held, never sent: Click 'Post' …" line. Press "Reviewed" —
   it leaves the pending list.
5. Add a second draft, press "Dismiss" — it leaves the list, and
   nothing it held ever runs afterwards.
6. Add a file-writing task ("write hello.txt with hello") and run it
   now — the file IS written (standing approval still works), AND a
   draft appears with its output.

## 3. App closed — Windows Task Scheduler (7.3)

1. Add a daily task for 2 minutes from now (e.g. now 14:03 → daily
   14:05, instruction "write wake-test.txt with fired-at-1405").
2. In the pane, the "Fire with the app closed" card shows Windows
   tasks registered. (The app syncs on startup; or press "Sync
   Windows tasks".)
3. In PowerShell: `Get-ScheduledTask | Where-Object { $_.TaskName
   -like 'ORA Dot*' }` → lists `ORA Dot - Task <id>` AND
   `ORA Dot Scheduler`. Check one trigger:
   `Get-ScheduledTask -TaskName 'ORA Dot - Task <id>' | Select-Object
   -ExpandProperty Triggers` → a CalendarTrigger at 14:05.
   Check wake: `(Get-ScheduledTask -TaskName 'ORA Dot - Task <id>'
   | Select-Object -ExpandProperty Settings).WakeToRun` → **True**.
4. **Close Dot completely** (quit the app, no tray icon).
5. Wait past 14:05. The file `wake-test.txt` appears in the workdir
   with the expected content, and the task row says last run 14:05.
6. Delete the Dot task in the pane (or disable it), press "Sync
   Windows tasks" → `Get-ScheduledTask` no longer lists
   `ORA Dot - Task <id>`.

## 4. PC asleep — wake timers (7.3)

1. Add a daily task for 2 minutes from now (different file, e.g.
   `wake-sleep-test.txt`).
2. Put the PC to **Sleep** (Start → Power → Sleep). Do NOT shut
   down — shutdown is not wakeable by a task.
3. Wait past the due time + 1 minute. The PC should wake on its
   own (screen on, fans up), run the task, and the file appears.
4. If the PC does NOT wake: check `powercfg /waketimers` output
   right after step 2 — if it lists no ORA Dot timer, the
   registration failed (go back to §3 step 3). If it lists the
   timer but the PC stayed asleep, the Windows power plan is
   blocking wake timers (see §0) — a Windows setting, not a Dot
   bug. Record which one it was.
5. Note: waking a PC that is **logged off** (no user signed in) is
   NOT covered — tasks run as the signed-in user. If Teji wants
   logged-off wake too, that needs stored credentials and is a
   separate decision, not this build.

## 5. Morning briefing (7.4)

1. Set the briefing to 2 minutes from now (delete the old digest
   first, or change its time — the pane only ever holds one).
2. Wait. A draft titled "Morning briefing" appears with a short
   summary. Read it: it must say what is new, and say plainly when
   there is nothing new — it must not invent documents or tasks
   that do not exist.
3. If the briefing invents items, that is a model-prompt failure:
   note the exact invented line for the follow-up (a dedicated
   digest-context tool is the planned fix).

## 6. Headless runner (spot check)

In PowerShell, from the install dir:

```
.\.venv\Scripts\python.exe -m ora_dot.scheduler_cli --due
```

It prints one JSON line (`{"ok": true, "ran": N, ...}`) and exits
0. With an unknown id it exits 1:

```
.\.venv\Scripts\python.exe -m ora_dot.scheduler_cli --task 999
```

## Pass / fail

- PASS: §1 all 5, §2 all 6 (especially: no post published, drafts
  appear, dismiss kills held actions), §3 all 6, §4 file appears
  after wake (or a §0 power-plan cause is recorded), §5 briefing
  is honest, §6 both commands behave.
- Anything that fails: record the exact step, what was seen, and
  the `Get-ScheduledTask` / `powercfg /waketimers` output.
