---
trigger: always_on
description: Language, BOM, handoff, worker escalation, and minimalism rules.
---

- Reply in Japanese.
- Encoding: `.ps1` = UTF-8 with BOM; all other text/code/config files = UTF-8 without BOM. Never rewrite text with a shell's default encoding; use explicit UTF-8 (`[IO.File]::ReadAllText/WriteAllText` + `UTF8Encoding($false)`) or the editor tool, including for delegated-worker output.
- `HANDOFF.md`: read at start if not injected (verify `branch`/`HEAD` vs git); update at milestones or before switching threads.
- Workers: run commands synchronously in foreground; report raw verification output without weakening checks or silent fallbacks; stop after 2 failed attempts or high-impact ambiguity with logs and 2-3 options. After cancelling a worker, verify it stopped before editing shared files.
- Numeric targets: state cold/warm and process-inclusive vs app-internal up front; for extreme startup/memory targets, measure a minimal platform probe before a large rewrite and report the platform floor.
- Naming/docs: do not use third-party product or trademark names in repo names, descriptions, README, comments, or commit messages unless requested; keep README to overview, features, build, and license.
- Rule/skill/`AGENTS.md` edits: omit general knowledge, tool schemas, and harness prompts; merge and prune duplicates; keep policies vendor/model-agnostic (concrete IDs/URLs/commands belong in `models.json`).
