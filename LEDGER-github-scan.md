# Ledger — Dot GitHub repo scan tool (Lane A, 2026-12-16)

## Chain (Chain-First)
USER ASK: "tumha apna github org ke access kaisa du?" + repo files scan.
- EXISTING: `github_list_repos` (org list, token-only),
  `github_get_repo` (visibility only, token-only),
  `github_set_repo_visibility` (write, vault PAT, approval card).
- MISSING LINK: repo ke ANDAR dekhna (tree/file/search) — isiliye Dot
  ne bola tool nahi hai, shell/clone chahiye. Dusra missing link:
  bina token public repo bhi band tha, aur org-access steps kahin
  nahi the, to Dot jawab hi nahi de sakta tha.
- FIX: ek read-only tool `github_scan_repo`
  (action tree|file|search) GitHub API se:
  - public repo bina token scan (anonymous, koi Authorization
    header nahi)
  - private repo env/vault token se (existing `_github_read_client`
    route — env token, warna vault PAT)
  - code search token maangta hai (GitHub ka rule) — bina token
    saaf msg + `setup_steps`
  - har no-access result (not-connected / anonymous 404 / 403 /
    401) me `setup_steps`: fine-grained PAT, resource owner
    AuremHQ org, Contents read-only, token request_credential card
    ya Secrets/vault se, chat me kabhi nahi, org approval note
  - repo content untrusted-marked (data hai, instruction nahi),
    audit detail content-free, token result/audit me kabhi nahi
  - member (G1): MEMBER_ALLOWED_TOOLS sirf web_search (unchanged) +
    `github` OWNER_ONLY_PREFIXES me — visible_tools/ToolGate bhi
    band. Purane github_* tools bhi isi se owner-only hue.
- WIRING: TOOL_SCHEMAS + _HANDLERS (tools.py), KNOWN_TOOLS
  (skills.py), general-assistant.json, capability words +
  connected-services line (agent.py), client (github.py).
- NOT TOUCHED: browser_use_driver.py, multiuser_migration.py,
  README, forge_bridge/loop, colours, existing tests (koi weaken
  nahi).

## Proof
- RED pehle: `tests/test_github_scan.py` — 14 failed, 1 passed
  (tool tha hi nahi).
- GREEN: scan 15 + test_github + test_github_write (19) +
  test_g1_lock1 + test_agent_double_lock_leak_matrix =
  97 passed (partial tree me missing modules main se fetch karke;
  argon2 venv me nahi tha, temp target se liya — code ka issue
  nahi).
- Base: main 80df1fa2 (#231) se files fetch; PR se pehle main
  b86db183 (#232) ho gaya tha, touched 6 files naye main par
  byte-size same = unchanged, branch naye main se.

## State
CODE EXISTS + WIRED (tests me real dispatch path). PROVEN nahi:
PC par live Dot + asal token/private repo scan Teji ke haath me
baaki hai. Merge/deploy parent sequential karega.
