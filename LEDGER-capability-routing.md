# Ledger — Capability-Routing & Reply-Quality Fix Pack (2026-12-16)

Base audit: main `b86db1831493b8920509523a366b8cb119c15e50` (#232);
reconciled after GitHub scan lane merged as #233 (`cb3eb44`). RED first: new test file collection failed with
`ImportError: cannot import name 'capability_routing'`.

## Chain / state

1. **Browser deferral — WIRED.** Repo/code/file task Browser Agent
   offer nahi deta; explicit website/login task de sakta hai.
   House rule 12 + intent/claim/skill routing + final strip.
2. **Capability self-check — WIRED.** Live tool/registry/MCP state se
   `checked: shell ✓, browser ✓, github ✓, github-mcp ✗, vision ✓`
   line; jhootha “tools/ability nahi” shell/GitHub ya OCR/VLM route
   me rewrite; asal missing par checked honest “nahi”; audit row
   `capability_check`.
3. **Vision — WIRED.** Frontend image bytes rakhta/bhejta hai
   (max 5, 5 MB), API validate karta hai, agent scope-isolated temp
   file se OCR first → VLM second chalata hai, base64 saved
   message/context me nahi jata, temp delete hota hai. Download/
   engine card par forge nahi; forge sirf asal route fail par.
4. **Approval card — WIRED.** GitHub clone request deterministic
   shell action ban kar approval card kholta hai; clone approval se
   pehle nahi chalta; prose “Kya ijazat hai?” final reply se strip.
5. **Forge progress / script mix — WIRED.** Gap sentence stage + %
   deta hai, pakka ETA nahi bolta, finish par popup announce karega,
   update sawaal nahi poochta. Status sawaal par ek line. Latin-majority
   reply me Devanagari sign Roman me saaf hota hai.
6. **MCP presets / governance — WIRED, ek link baaki.** Official
   Time `mcp-server-time==2026.12.5` aur GitHub
   `ghcr.io/github/github-mcp-server:2.3.0` read-only presets;
   approval + server-side SkillSpector scan bina add nahi; Docker
   latest/bare image refused; native duplicates nahi; env naam hi,
   token chat/UI me nahi. PDF/Excel Darja-2 forge route prompt/guard
   me hai, direct install nahi. **Baaki link:** pdfplumber/pandas
   Darja-2 whitelist/pin ka asal forge skill abhi bana nahi — is
   liye Fix 6 PROVEN nahi.

## Proof

- New regression: **25 passed** (agent S1, clone approval card,
  image OCR context included).
- Relevant existing suites in overlay test tree: pehle
  **252 passed, 13 failed** — 5 truthfulness failures is pack me
  fix hue (checked/next-step reply gap gate me preserve), baaki
  partial-tree missing modules the; missing main modules fetch
  karke woh 8 bhi pass hue. Full backend suite is partial tree se
  nahi chala; CI state merge se pehle padhna hai, green claim nahi.
- Frontend 3 changed files esbuild transform OK; full `tsc` partial
  tree se nahi chala.

## Not PROVEN

PC deploy, Teji screen par S1/S2 live flow, camera photo, forge popup,
MCP preset add/scan aur GitHub token route abhi proof nahi. Merge ke
baad PC backup + SHA + restart + health/UI/Loop + S1/S2 chalana hai.
Sibling lanes (GitHub scan tool, vision tool) agent/skills/App files
overlap karte hain — merge sequential, ek-ek karke, conflict par
reconcile; stale copy push nahi karni.
