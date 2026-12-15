---
trigger: always_on
description: Language, encoding, workflow, benchmarks, storage, contracts, naming, and config hygiene.
---

- Reply in Japanese.
- **Encoding & remote I/O**: `.ps1` = UTF-8 with BOM (CRLF); other text/code/config = UTF-8 without BOM (LF); strip leading UTF-8 BOM and `\r` on external inputs. Write raw bytes; pipe remote payloads in binary LF/base64; run remote scripts via `-c` or temp file, `< /dev/null` only on non-piped stdin (never pipe-reading `ssh`/shell).
- **Workflow**: verify CI after `git push`; stop after 2 failed attempts or high-impact ambiguity with logs and 2-3 options; leave browser launch/login, MCP setup, and remote web/app AI triggering to the user; never automate third-party web/app AI UIs.
- **Benchmarks**: measure a minimal platform floor before large rewrites for extreme targets.
- **Schema & storage**: on saved format changes, stop and ask: migrate & delete old (default), or keep reading old; validate inputs/targets before mutating/consuming state, reject loose bool/empty-string coercion, and preserve data, secrets, and untouched keys on partial/re-run/dry-run/error paths.
- **Code & contracts**: keep functions `<80` lines and config/CLI parsing table-driven; move `>20`-line embedded scripts to files; share one contract/helper across producer/consumer, sync/validate, API/MCP/CLI, and `.sh`/`.ps1` twins.
- **Naming & docs**: omit third-party product/trademark names in repo names, descriptions, README, comments, and commits unless requested; keep README to overview, features, build, and license.
- **Agent config**: use bare imperatives without rationale; omit model-known facts, tool schemas, and harness prompts; merge into existing items, prune duplicates, and stay vendor/model/harness-agnostic.
