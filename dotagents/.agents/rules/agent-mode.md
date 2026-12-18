---
trigger: always_on
description: Slot delegation, batching, read hygiene, review, and config ownership.
---

- Use shared default config only (no project overrides) and non-default workflows only on request; on resume, verify live git/task state and relaunch only missing children (never poll).
- Follow `mode_policy` and `worker`/`review` slots in priority order (primary first, then `fallbacks` on quota/rate-limit/error): delegate `>=3`-file edits, broad scans, test/doc batches, and 1st-pass reviews to cross-provider slots; fix clear 1-2 file edits directly. Normal workers never re-delegate.
- Split by natural subsystem boundaries (no fixed micro-file counts), capped at `<=8` workers/wave (or serial local-mode limits). Pass short inline briefs for `1-2` workers; for `>=3` parallel workers, write shared contracts once to `.handoff/contract.md` (`<=60`L) and fan out via one thin dispatcher (`low` variant, zero repo reads/edits) so the orchestrator wakes once with one summary (`<=15`L/worker).
- Read hygiene (keep quality): orchestrator reads architecture/security/contract cores, review proofs, and `git diff`, avoiding boilerplate/giant-test/PASS-log dumps (search -> line-range reads; tail/failure output). Workers do search -> `<=200`L read -> edit -> targeted check; orchestrator runs the single-entry check once at integration (fix moved pins; never weaken assertions) and before completion.
- Run one fresh context-free full-repo `review` per milestone at a fixed bar (repo root only; strip intent/rationale/scope/history/prior findings/claimed tests; advance only at 0 findings); verify directly and own data-loss/API/schema choices.
- Never create/edit `models.json`, `mcp.json`, or editor lockfiles unless asked; stop and ask on slot conflicts.
