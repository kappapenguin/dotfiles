---
trigger: always_on
description: Language, encoding, safety, storage, contracts, and naming.
---

- Reply in Japanese.
- `.ps1`: UTF-8 BOM + CRLF (no `utf8NoBOM`/`rg`; pass native-arg JSON as base64); other text/code/config: UTF-8 no-BOM + LF; strip leading UTF-8 BOM and `\r` on external inputs. Write raw bytes (script-edit BOM+CRLF; use unique multi-line anchors). Pipe remote payloads in binary LF/base64; run remote scripts via `-c` or temp file, `< /dev/null` only on non-piped stdin (never pipe-reading `ssh`/shell).
- Verify CI after `git push`; never stage report/handoff files. Stop after 2 failures or high-impact ambiguity with logs and 2-3 options. Leave browser launch/login, MCP setup, and remote web/app AI triggers to the user; never automate third-party web/app AI UIs. Cite only fresh re-run results and file paths; quote only failures.
- On saved-format changes, stop and ask: migrate & delete old (default) or keep reading old. Validate inputs/targets before mutating/consuming state, reject loose bool/empty-string coercion, and preserve data, secrets, and untouched keys on partial/re-run/dry-run/error paths.
- Keep functions `<80` lines and config/CLI parsing table-driven; extract `>20`-line embedded scripts to files; share one contract/helper across producer/consumer, sync/validate, API/MCP/CLI, and `.sh`/`.ps1` twins; measure a minimal platform floor before extreme-target rewrites.
- Omit unrequested third-party product/trademark names in repo names, descriptions, README, comments, and commits; limit README to overview, features, build, and license.
