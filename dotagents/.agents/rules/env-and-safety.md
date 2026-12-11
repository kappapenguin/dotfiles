---
trigger: always_on
description: Language, encoding, execution, escalation, targets, naming, and rule-editing rules.
---

- Reply in Japanese.
- Encoding: `.ps1` = UTF-8 with BOM (CRLF); all other text/code/config files = UTF-8 without BOM (LF). Write UTF-8 explicitly (never shell defaults), including delegated output.
- Execution: run commands synchronously in the foreground, prefer repo single-command check/sync entrypoints over multi-step ad-hoc commands, bound/filter large command output before reading, report raw verification output, and never weaken checks or add silent fallbacks. In Windows PowerShell 5.1, pipe inline Python via stdin (`@'...'@ | python -`), not `-c`.
- Cross-platform CI: require `encoding="utf-8", errors="replace"` on Python `subprocess` `text=True` calls (ja-JP `cp932` hides en-US `cp1252` failures); keep Git mode `100755` on executable/shell scripts added on Windows; after `git push`, verify CI passes on every matrix OS before reporting done.
- Escalation: stop after 2 failed attempts or high-impact ambiguity, with logs and 2-3 options. After cancelling a worker, verify it stopped before editing shared files.
- Numeric targets: state cold/warm and process-inclusive vs app-internal up front; for extreme startup/memory targets, measure a minimal platform probe before a large rewrite and report the platform floor.
- Naming/docs: do not use third-party product or trademark names in repo names, descriptions, README, comments, or commit messages unless requested; keep README to overview, features, build, and license.
- Rule/skill edits: omit obvious/general knowledge, tool schemas, and harness prompts; merge and prune duplicates; keep prose vendor/model-agnostic (IDs/URLs/commands belong in config).
