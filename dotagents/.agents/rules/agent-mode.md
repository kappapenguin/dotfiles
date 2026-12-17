---
trigger: always_on
description: Slot delegation, sharding, review, and config ownership.
---

- Use shared default config only (no project overrides) and non-default workflows only on request; on resume, verify live git/task state and relaunch only missing children (never poll).
- Follow `mode_policy` and `worker`/`review` slots; never re-delegate from children and fix small/trivial edits directly.
- For multi-file edits, freeze contracts (schemas, signatures, file lists) and run `<=8`-file disjoint-write `worker` batches (unless overridden by serial local-mode limits) with an identical contract prefix (paths last), line-range reads, and quiet tail-limited checks.
- Shard multi-repo or `>8`-file/`>3,000`-line read scans by repo/subsystem; run one fresh context-free full-repo `review` pass per milestone (not micro-batches)—audit the entire repository/codebase at the same fixed bar every round (never shift depth/focus per round; advance only after zero issues), strip author intent, rationale, scope limits, change history, prior findings, and claimed test results, and point only to the repo root—verify findings against code/contracts (reproduce behavioral bugs with a regression test, verify structural/dead-code/config defects directly, and clarify non-issues in-repo so fresh re-audits converge), and own data-loss/API/schema choices.
- Run the repo single-entry check after refactors (fix moved source-text pins; never weaken assertions) and full validation once before push/completion.
- Never create/edit `models.json`, `mcp.json`, or editor lockfiles unless asked; stop and ask on slot conflicts.
