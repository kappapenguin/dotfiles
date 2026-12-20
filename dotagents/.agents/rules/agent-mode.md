---
trigger: always_on
description: Slots, batching, read limits, staged review, and config ownership.
---

- Shared default config only (no project overrides); non-default workflows only on request. On resume, check git/task state and relaunch only missing children.
- Follow `mode_policy` and `worker`/`review` slots (`fallbacks` on error/quota): delegate `>=3`-file edits, broad scans, test/doc batches, and 1st-pass reviews cross-provider; edit 1-2 clear files directly. Workers never re-delegate.
- Split by natural boundaries (`<=8`/wave; serial locally): inline for `1-2`; for `>=3`, write `.handoff/contract.md` (`<=60`L) once and fan out via one thin `low` dispatcher (zero repo reads/edits, one `<=15`L/worker summary).
- Reads & checks: search/outline-first `<=200`L reads and failure tails (skip rescanning enforced checks). Run single-entry check at integration/completion; never weaken assertions.
- Staged review: converge context-free `review` on diff + direct callers/callees/twins/contracts (`<=8` `[P0]`-`[P2]`/round, no `[P3]`) to 0; add one fresh full-repo `review` gate (`<=4` shards) for cross-cutting/release/audits.
- Never create/edit `models.json`, `mcp.json`, or lockfiles unless asked; stop and ask on slot conflicts.
