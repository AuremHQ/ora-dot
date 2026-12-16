# Phase 2+3 — Data Deewar + Agent Double-Lock (integration note)

> Status: DRAFT PR, merge NAHI. Base: main `ff32da6c`. Colours/UI untouched.
> Hard rule: owner ka personal data kabhi owner scope se bahar nahi.
> Phase 0/1 (users + auth) parallel chal raha hai — ye lane sirf NAYE
> module/test files laya hai, koi existing file edit nahi, taaki takrao na ho.

## Naye files

- `backend/ora_dot/user_wall.py` — Phase 2 data deewar
- `backend/ora_dot/agent_double_lock.py` — Phase 3 double-lock
- `tests/test_user_wall_leak_matrix.py` — leak matrix (Phase 2)
- `tests/test_agent_double_lock_leak_matrix.py` — leak matrix (Phase 3)

## Phase 2 — kya band hai

- **Har table `user_id` filter:** `USER_SCOPED_TABLES` registry +
  `build_scoped_select()` hamesha `WHERE user_id = ?` se shuru hota hai;
  `extra_where` me `user_id`/`OR`/`UNION`/`;`/comment = refuse.
  Unregistered table = fail closed (nayi table chup-chaap leak nahi hogi).
- **ScopedStore:** insert/get/list/update/delete sab `ctx.user_id` par
  pinned. Dusre user ka resource = missing jaisa hi **404**, koi
  existence leak nahi, `cross-user-attempt` audit (content kabhi nahi).
- **Per-user folders:** `data/users/<user_id>/`; `resolve_user_path()`
  allow-list — `..`, absolute, `~`, drive letter, symlink escape sab 404.
  Owner bhi apne folder me band; user_id khud path nahi ban sakta.
- **Search index:** rows me `user_id`, search pehle user filter phir
  content match; dusre ka doc = 404 + audit.
- **Background jobs/triggers:** creator ka `user_id` context carry hota
  hai; payload ke `user_id`/`role`/`is_owner` claims strip. Owner rights
  sirf server-HMAC-signed owner job ko milte hain — user job, forged ya
  unsigned owner claim plain `user` par downgrade + audit. Scheduler
  process owner hone se koi rights nahi milte.
- **Migration (code me safe, asal PC data touch nahi):**
  `migrate_add_user_id()` = backup pehle (overwrite refuse) → row counts
  → ek transaction (column + purane rows OWNER ko backfill + index) →
  row counts dobara, exact match warna rollback. Idempotent.
  `restore_from_backup()` rollback ke liye. Caller connection deta hai;
  module khud koi real DB nahi kholta.

## Phase 3 — double-lock

- **Lock 1 (model):** prompt assembly sirf current user ke items se
  (`assemble_prompt`), foreign item drop + audit. Owner-only tools user
  ko list hi nahi hote (`visible_tools`). System instruction
  (`MODEL_REFUSAL_INSTRUCTION`) model ko cross-user/owner-data refuse
  karne aur chat identity claims jhooth manne ko kehta hai.
  `detect_cross_user_request()` pre-model tripwire.
- **Lock 2 (server):** `ToolGate.authorize/enforce` har tool call
  dobara check karta hai — owner-only tool, dusre ka `user_id`/role
  claim, dusre ka resource, ya allow-list bahar path (`../` band) =
  **404 + refusal + `cross-user-attempt` audit**. Model Lock 1 tod bhi
  de to Lock 2 call rokta hai (test se proven).
- **Owner-only band (user ke liye):** forge, shell, browser,
  credentials (+ vault, desktop).
- **Quota server-side:** 100/day per user (`QuotaLimiter`, sqlite
  persist — reconnect se reset nahi), owner uncapped.
  `PriorityJobQueue`: owner lane pehle, andar FIFO.

## Phase 0/1 integration checklist (us lane ke merge ke baad)

1. Auth se `UserContext(user_id, role)` banao — client/model payload se kabhi nahi (`resolve_context` spoof lock lagao).
2. Har real table `USER_SCOPED_TABLES` me register karo; jo table register nahi, us par scoped query refuse hogi — ye jaan-bujh kar hai.
3. Existing query paths ko `ScopedStore` / `build_scoped_select` par le jao; file paths `resolve_user_path` se; search `UserSearchIndex` se.
4. Scheduler/trigger enqueue par `make_job`/`make_trigger` (server signing key ke saath), run par `run_background_job`.
5. Agent loop me: `visible_tools` se tool list, `assemble_prompt` se prompt, har tool call se pehle `ToolGate.enforce`, request shuru me `QuotaLimiter.check_and_consume` + `PriorityJobQueue`.
6. Audit sink ko existing audit table se jodo — event `cross-user-attempt`, sirf ids/kind, content kabhi nahi.
7. Migration asal data par sirf owner ke GO ke baad, backup verify karke chalao — is PR me asal PC data touch nahi hua.

## Tests

`pytest tests/test_user_wall_leak_matrix.py tests/test_agent_double_lock_leak_matrix.py`
— 107 passed (owner/user-A/user-B har surface: tables, folders, search,
jobs/triggers, migration backup+rowcount+rollback, prompt, tool gate,
quota, priority queue). Synthetic data only.
