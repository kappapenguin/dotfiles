---
trigger: always_on
description: Slot delegation, sharding, review, and config ownership.
---

- Use shared default config only (no project overrides) and non-default workflows only on request; on resume, verify live git/task state and relaunch only missing children (never poll).
- Follow `mode_policy` and `worker`/`review` slots; never re-delegate from children, pass non-inherited provider targets as JSON strings, and fix small/trivial edits directly.
- For multi-file edits, freeze contracts (schemas, signatures, file lists) and run `<=8`-file disjoint-write `worker` batches with an identical contract prefix (paths last), line-range reads, and quiet tail-limited checks.
- Shard multi-repo or `>8`-file/`>3,000`-line read/review scans by repo/subsystem; run one fresh `review` pass per milestone diff (not micro-batches), accept findings only once reproduced and add a regression test, and own data-loss/API/schema choices.
- Run the repo single-entry check after refactors (fix moved source-text pins; never weaken assertions) and full validation once before push/completion.
- Never create/edit `models.json`, `mcp.json`, or editor lockfiles unless asked; stop and ask on slot conflicts.
