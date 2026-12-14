---
trigger: always_on
description: Language, encoding, workflow escalation, benchmark floor, schema migration, naming, and config hygiene.
---

- Reply in Japanese.
- **Encoding & remote I/O**: `.ps1` = UTF-8 with BOM (CRLF); all other text/code/config = UTF-8 without BOM (LF). Write raw bytes; pipe remote payloads in binary LF (or base64); run remote scripts via `-c` or temp file, using `< /dev/null` only on non-piped stdin readers (never pipe-reading `ssh`/shell).
- **Workflow**: verify CI passes after `git push`; stop after 2 failed attempts or high-impact ambiguity with logs and 2-3 options; leave browser launch/login, MCP setup, and remote web/app AI triggering to the user—never automate third-party web/app AI UIs.
- **Benchmarks**: measure a minimal platform floor before large rewrites for extreme targets.
- **Schema & storage**: on saved data/config format changes, stop and ask: migrate & delete old format (default), or keep reading old structure; never drop stored data silently.
- **Naming & docs**: omit third-party product/trademark names in repo names, descriptions, README, comments, and commit messages unless requested; keep README to overview, features, build, and license.
- **Agent config**: use bare imperatives without rationale; omit model-known facts, tool schemas, and harness prompts; merge into existing items, prune duplicates, and keep prose vendor/model/harness-agnostic.
