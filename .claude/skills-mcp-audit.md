# Skills and MCP audit (scope: this repo folder only)

Audited 2026-12-15 by reading the tree (observed, not assumed).

## Skills
- `backend/ora_dot/skills` is the app's own runtime skill definitions (JSON; a product feature, not a Claude skill). Not scanned in this PR.
- No project-level Claude skills (`.claude/skills/`, `.agents/skills/`) existed before this PR.

## MCP
- No `.mcp.json` in this repo. `README.md` documents Dot as an MCP *server* (Dot as a tool) and an MCP *client* (`backend/ora_dot/mcp_client.py`) — product features, configured at runtime, not committed config.

## Added by this PR
`.claude/agents/{design,arch,dev,qa,deploy}.md` — text prompts only. No new skills or MCP servers installed.
Rule: no skill/MCP is added without a SkillSpector scan recorded here.
