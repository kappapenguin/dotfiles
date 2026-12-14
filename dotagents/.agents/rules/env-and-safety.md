---
trigger: always_on
description: Language, encoding, workflow escalation, benchmark floor, schema migration, naming, and config hygiene.
---

- Reply in Japanese.
- **Encoding & remote I/O**: `.ps1` = UTF-8 with BOM (CRLF); all other text/code/config = UTF-8 without BOM (LF). Write files as raw bytes; pipe remote payloads in binary LF (or base64), and run remote scripts via `-c` or temp file with `< /dev/null` only on non-piped stdin readers (never a pipe-reading `ssh`/shell).
- **Workflow**: after `git push`, verify CI passes before reporting done; stop after 2 failed attempts or high-impact ambiguity with logs and 2-3 options; leave browser launch, login, MCP connection, and remote web/app AI triggering to the user—never use browser/DevTools automation to launch or drive third-party web/app AI UIs.
- **Benchmarks**: measure a minimal platform floor before large rewrites for extreme targets.
- **Schema & storage changes**: when a change alters saved data or config formats, stop and ask: migrate data and delete the old format (default), or keep reading the old structure; never drop stored data silently.
- **Naming & docs**: do not use third-party product or trademark names in repo names, descriptions, README, comments, or commit messages unless requested; keep README to overview, features, build, and license.
- **Agent config**: omit model-known facts, tool schemas, and harness prompts; merge into existing items, prune duplicates, and keep prose vendor/model-agnostic.
