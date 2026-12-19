---
trigger: always_on
description: Slot delegation, batching, read hygiene, staged review, and config ownership.
---

- Use shared default config only (no project overrides) and non-default workflows only on request; on resume, verify git/task state and relaunch only missing children (never poll).
- Follow `mode_policy` and `worker`/`review` slots in order (primary, then `fallbacks` on quota/rate-limit/error): delegate `>=3`-file edits, broad scans, test/doc batches, and 1st-pass reviews to cross-provider slots; edit 1-2 clear files directly. Workers never re-delegate.
- Split by natural boundaries (`<=8` workers/wave; serial in local mode). Use inline briefs for `1-2` workers; for `>=3` parallel workers, write `.handoff/contract.md` (`<=60`L) once and fan out via one thin dispatcher (`low` variant, zero repo reads/edits, one `<=15`L/worker summary).
- Read hygiene: read core contracts/security, proofs, and `git diff`; use search/outline-first `<=200`L reads and failure tails (skip bulk test/PASS dumps; audit validators/CI instead of rescanning enforced mechanical checks). Run the single-entry check once at integration (fix moved pins; never weaken assertions) and before completion.
- Staged review: converge context-free `review` passes on changed files + direct callers/callees/twins/contracts (strip intent/rationale/history/prior findings/claimed tests; `<=8` `[P0]`-`[P2]`/round, no `[P3]`, no unrelated-file creep) to 0; for cross-cutting/release milestones or audits, add one fresh context-free full-repo `review` gate (repo root only; `<=4` shards on large repos; loop back on findings). Verify directly; own data-loss/API/schema choices.
- Never create/edit `models.json`, `mcp.json`, or editor lockfiles unless asked; stop and ask on slot conflicts.
