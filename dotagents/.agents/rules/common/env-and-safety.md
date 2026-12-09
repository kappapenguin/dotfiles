---
trigger: always_on
description: Language, BOM, handoff, worker escalation, and minimalism rules.
---

- Reply in Japanese.
- Encoding: `.ps1` = UTF-8 with BOM; all other text/code/config files = UTF-8 without BOM.
- `HANDOFF.md`: read at start if not auto-injected (verify `branch`/`HEAD` vs git); update at milestones or before switching threads.
- Delegated workers: run commands synchronously in foreground (never background and return early); report raw verification output without weakening checks or silent fallbacks; stop after 2 failed attempts or high-impact ambiguity with logs and 2-3 options for Orchestrator.
- Rule/skill/`AGENTS.md` updates: omit everything the agent already knows (general knowledge, tool schemas, harness prompts); merge into existing files before adding new ones, prune cross-file duplicates/stale text on every edit, keep policies vendor/model-agnostic (store concrete model IDs, URLs, and runtime commands in config files like `models.json`), and retain only durable personal policies and non-obvious constraints.
