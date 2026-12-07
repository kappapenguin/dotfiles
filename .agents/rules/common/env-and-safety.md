---
trigger: always_on
description: Global reply language, BOM encoding, handoff, escalation, and update-minimalism rules.
---

# Environment & Safety

- Reply in Japanese; keep code, commands, paths, identifiers, and logs as-is.
- `.ps1` = UTF-8 **with** BOM; `.md`/`.json`/`.jsonc` = UTF-8 **without** BOM.
- Read root `HANDOFF.md` first if present (check `branch`/`HEAD` against git); update it at milestones or before switching threads.
- Delegated workers: stop after 2 failed attempts or high-impact ambiguity; return logs plus 2-3 options to the Orchestrator.
- **Update rule**: when creating or updating rules, skills, or `AGENTS.md`, never write knowledge Neon already knows; keep only personal policies, exact IDs/commands, and non-obvious constraints.
