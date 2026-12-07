---
trigger: always_on
description: Language, BOM, handoff, worker escalation, and minimalism rules.
---

- Reply in Japanese.
- Encoding: `.ps1` = UTF-8 with BOM; `.md`/`.json`/`.jsonc`/`.mjs` = UTF-8 without BOM.
- `HANDOFF.md`: read at start if not auto-injected (verify `branch`/`HEAD` vs git); update at milestones or before switching threads.
- Delegated workers: stop after 2 failed attempts or high-impact ambiguity; return logs and 2-3 options to Orchestrator.
- Rule/skill/`AGENTS.md` updates: omit everything the agent already knows (general knowledge, tool schemas, harness prompts); merge into existing files before adding new ones, prune cross-file duplicates/stale text on every edit, and keep only personal policies, exact IDs/commands, and non-obvious constraints.
