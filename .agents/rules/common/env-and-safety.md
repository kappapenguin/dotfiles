---
trigger: always_on
description: Environment, PowerShell, secrets, handoff, escalation, and update-minimalism rules for all agents.
---

# Environment & Safety

- Reply in Japanese; keep code, commands, paths, identifiers, and logs exactly as-is.
- Windows PowerShell 5.1: never use `&&` or `||`; chain with `;` and check `$LASTEXITCODE`. `.ps1` with Japanese = UTF-8 **with** BOM; `.md`/`.json`/`.jsonc` = UTF-8 **without** BOM. Never print, log, or commit secrets.
- Read root `HANDOFF.md` first if present.
- Delegated workers: after 2 failed attempts or high-impact ambiguity, stop and return logs plus 2-3 options to the Orchestrator.
- **Update rule**: when creating or updating rules, skills, or `AGENTS.md`, never write knowledge Neon already knows; keep only personal policies, exact IDs/commands, and non-obvious constraints.
