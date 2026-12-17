---
name: adversarial-audit
description: 9-axis audit/refactor loop to zero issues. Don't use for routine reviews.
---

1. **Dual Full-Repo 9-Axis Audit**: freeze passing `<audited_sha>` and run two independent context-free read-only audits over the entire repository (ignoring untracked root `HANDOFF.md` / `WAVE_REPORT.md`) with `[P0]`-`[P2]` `file:line` proof across all 9 axes (strip intent, rationale, scope limits, history, prior findings, and claimed tests; give only repo root, fixed criteria, and exclusive sentinel rule: forbid `ZERO_REMAINING_ISSUES` when any finding exists, emit it alone on the last line only at 0 findings):
   - **Decomposition**: split monoliths behind compatible facades; split functions `>=80L`.
   - **Deduplication**: unify twins/siblings (`.sh`/`.ps1`, producer/consumer, API/MCP/CLI, helpers).
   - **Dead Code & Complexity**: remove unreachable/unused paths; flatten deep control flow.
   - **Speed & Latency**: cut N+1 queries/subprocesses, lock contention, sync loop I/O, missing indexes.
   - **Power & Wakeups**: backoff idle polling, pause hidden UI timers, cut timer/healthcheck churn.
   - **Bugs & Edge Cases**: fix race/TOCTOU, pipe/SIGPIPE, BOM/EOL encoding, null/bool/EOF coercion, truncation, partial failure.
   - **Security & Secrets**: enforce least-privilege roles/CORS/CSRF/headers, safe path/tar/argv bounds, zero secret exposure.
   - **Memory & Storage**: bound caches/queues/buffers/log rotation, precompile artifacts, vacuum DB growth.
   - **Latest Stable & Test Coverage**: align runtimes, containers, CI actions, and libraries to current stable; drop unrequested legacy shims; cover critical paths and edge cases with regression tests.
2. **Refactor & Sweep**: apply contract-first batch refactors, then sweep twin parity, strict type/empty/EOF coercion, validate-before-mutate, bounded buffers/KDF, and non-starvation; re-measure in-scope live host telemetry.
3. **Converge**: on follow-up rounds, clarify any non-issues in-repo and run fresh context-free dual audits over the entire updated repository at the same fixed bar without diff-only/subsystem scoping, prior-round context, or per-round depth shifts; advance or emit `ZERO_REMAINING_ISSUES` only when both return 0 findings and standalone `ZERO_REMAINING_ISSUES` on the final line.
