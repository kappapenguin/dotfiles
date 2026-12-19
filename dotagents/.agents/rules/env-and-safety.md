---
trigger: always_on
description: Language, encodings, repo ops, format changes, and code constraints.
---

- Reply in Japanese.
- Encodings: `.ps1` = UTF-8 BOM+CRLF; `.cmd`/`.bat` = UTF-8 no-BOM+CRLF; other text = UTF-8 no-BOM+LF.
- Repo ops: verify CI after `git push`; keep root minimal, put tracked docs in `docs/`, exclude `.handoff/`, `.reports/`, and `.secrets/` via `.git/info/exclude` only (never stage; keep local secrets in `.secrets/`, never read or echo values). Stop after 2 identical failures or high-impact ambiguity with logs and 2-3 options. Leave login, MCP setup, and third-party AI UI triggers to the user; close headless browsers right after checks. Cite fresh paths/results; quote only failures.
- State: stop and ask on saved-format changes (`drop/reset` vs `migrate & delete old` vs `keep old`; no `*_v2.*` proliferation); preserve untouched keys and secrets.
- Structure: functions `<80`L; extract `>20`L embedded scripts; share one contract across producer/consumer, sync/validate, API/MCP/CLI, and `.sh`/`.ps1` twins; measure a minimal floor before extreme rewrites; omit unrequested trademarks.
