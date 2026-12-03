# DTS held-out set — SEALED, OWED-TEJI

This directory holds the sealed held-out set (≥100 tasks). It is EMPTY on
purpose right now.

- Sealing the held-out set needs Teji's approval before it is sealed
  (decisions.md D-10). That approval has NOT been given. Do NOT fill this
  directory until Teji approves the set.
- Using patterns from Teji's 58 real conversations needs his consent.
  No consent has been given. NO real-conversation-derived task may be
  placed here (or in dev/) until `tests/dts/consent.json` records it.
- Only X4 (test writer) and FR (final reviewer) may run the held-out set.
  Implementers never see it. The harness enforces this by role
  (`scorecard.dts.load_heldout(role=...)` — roles "x4"/"fr" only).
- Held-out task files must set `"sealed": true` and use ids that do not
  collide with the dev set.
