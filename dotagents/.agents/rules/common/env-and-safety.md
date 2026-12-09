---
trigger: always_on
description: Language, BOM, handoff, worker escalation, and minimalism rules.
---

- Reply in Japanese.
- Encoding: `.ps1` = UTF-8 with BOM; all other text/code/config files = UTF-8 without BOM.
- `HANDOFF.md`: read at start if not injected (verify `branch`/`HEAD` vs git); update at milestones or before switching threads.
- Workers: run commands synchronously in foreground; report raw verification output without weakening checks or silent fallbacks; stop after 2 failed attempts or high-impact ambiguity with logs and 2-3 options.
- Rule/skill/`AGENTS.md` edits: omit general knowledge, tool schemas, and harness prompts; merge and prune duplicates; keep policies vendor/model-agnostic (concrete IDs/URLs/commands belong in `models.json`).
