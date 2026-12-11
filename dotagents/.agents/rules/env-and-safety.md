---
trigger: always_on
description: Language, encoding, execution, escalation, targets, naming, and documentation rules.
---

- Reply in Japanese.
- Encoding: `.ps1` = UTF-8 with BOM (CRLF); all other text/code/config files = UTF-8 without BOM (LF). Never rewrite text with a shell's default encoding; use explicit UTF-8 (`[IO.File]::ReadAllText/WriteAllText` + `UTF8Encoding($false)`) or the editor tool, including for delegated-worker output.
- Execution: run commands synchronously in the foreground and report raw verification output; never weaken checks, skip failing assertions, or add silent fallbacks. In Windows PowerShell 5.1, pipe inline Python via stdin (`@'...'@ | python -`) rather than `-c` (quote stripping), and send LF UTF-8 `bytes` to `subprocess.run(..., input=...)` without `text=True`.
- Escalation: stop after 2 failed attempts or high-impact ambiguity, with logs and 2-3 options. After cancelling a worker, verify it stopped before editing shared files.
- Numeric targets: state cold/warm and process-inclusive vs app-internal up front; for extreme startup/memory targets, measure a minimal platform probe before a large rewrite and report the platform floor.
- Naming/docs: do not use third-party product or trademark names in repo names, descriptions, README, comments, or commit messages unless requested; keep README to overview, features, build, and license.
- Rule/skill edits: omit general knowledge, tool schemas, and harness prompts; merge and prune duplicates; keep policies vendor/model-agnostic (concrete IDs/URLs/commands belong in config, not prose).
