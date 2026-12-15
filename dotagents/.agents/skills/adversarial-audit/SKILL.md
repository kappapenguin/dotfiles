---
name: adversarial-audit
description: 9-axis audit/refactor loop to zero issues. Don't use for routine reviews.
---

1. **Dual 9-Axis Audit**: freeze passing `<audited_sha>` and run two independent read-only sharded audits requiring `file:line` proof across all 9 axes:
   - **Decomposition**: split monoliths behind compatible facades; split functions `>=60-80L`.
   - **Deduplication**: unify twins/siblings (`.sh`/`.ps1`, producer/consumer, API/MCP/CLI, helpers).
   - **Dead Code & Complexity**: remove unreachable/unused paths; flatten deep control flow.
   - **Speed & Latency**: cut N+1 queries/subprocesses, lock contention, sync loop I/O, missing indexes.
   - **Power & Wakeups**: backoff idle polling, pause hidden UI timers, cut timer/healthcheck churn.
   - **Bugs & Edge Cases**: fix race/TOCTOU, pipe/SIGPIPE, null/bool/EOF coercion, truncation, partial failure.
   - **Security & Secrets**: enforce least-privilege roles/CORS/CSRF/headers, safe path/tar/argv bounds, zero secret exposure.
   - **Memory & Storage**: bound caches/queues/buffers/log rotation, precompile artifacts, vacuum DB growth.
   - **Latest Stable**: align runtimes, containers, CI actions, and libraries to current stable; drop unrequested legacy shims.
2. **Refactor & Sweep**: apply contract-first batch refactors, then sweep twin parity, strict type/empty/EOF coercion, validate-before-mutate, bounded buffers/KDF, and non-starvation; re-measure in-scope live host telemetry.
3. **Converge**: on Round 2+, audit diff-first against `<audited_sha>`; emit `ZERO_REMAINING_ISSUES` only when fresh dual audits find zero reproducible defects or high-impact improvements.
