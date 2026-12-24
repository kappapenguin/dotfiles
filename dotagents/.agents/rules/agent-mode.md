---
trigger: always_on
description: Planning, slots, fan-out, read limits, staged review, and config.
---

- Default config only (no project overrides); opt-in workflows on request. On resume, check git/tasks and relaunch only missing children.
- Follow `mode_policy` and `worker`/`review` slots (`fallbacks` on error/quota): author plans in main; edit `1-2` clear files directly, and delegate `>=3`-file edits, broad recon, test/doc batches, and 1st-pass reviews cross-provider. Leaf workers never re-delegate.
- Planning (never delegate plan drafting): if scanning `>3` unread repo files or unfamiliar external specs, delegate fact-only recon to `worker` (`<=15`L/worker: `file:line` contracts/checks, zero raw dumps or draft plans); otherwise run `<=1` batched turn of outline/`<=200`L reads in main. Synthesize the plan in main without re-reading settled files.
- Split by natural boundaries (`<=8`/wave; serial locally): spawn `1-2` children directly; **never spawn `>=3` parallel children from main** (edits, recon, or reviews)—write `.handoff/contract.md` (`<=60`L) once and spawn **one** thin `low` `worker` dispatcher (authorize child fan-out, zero repo reads/edits, one `<=15`L/worker summary).
- Reads & checks: search/outline-first `<=200`L reads and failure tails (skip rescanning enforced checks); run single-entry check at integration/completion and never weaken assertions.
- Staged review: converge context-free `review` on diff + direct callers/callees/twins/contracts (`<=8` `[P0]`-`[P2]`/round, no `[P3]`) to 0; add one fresh full-repo `review` gate (`<=4` shards; thin dispatcher if `>=3`) for cross-cutting/release/audits.
- Never create/edit `models.json`, `mcp.json`, or lockfiles unless asked; stop and ask on slot conflicts.
