---
name: adversarial-audit
description: Multi-round audit + refactor loop across all 9 quality/ops axes until zero issues remain. Don't use for routine reviews.
---

1. **Freeze & Full-Coverage Sharded Dual Audit**: freeze the passing tree (`<audited_sha>`) and run independent read-only audits requiring `file:line` proof across all **9 evaluation axes**:
   - **Decomposition**: split monoliths behind compatible facades; decompose functions `>=60-80L` cleanly.
   - **Deduplication**: unify sibling/twin logic (`.sh`/`.ps1`, producer/consumer, API/MCP/CLI, shared helpers).
   - **Dead Code & Complexity**: remove unreachable/unused paths and flatten deep control flow.
   - **Speed & Latency**: eliminate N+1 queries/subprocesses, lock contention, sync loop I/O, and missing indexes.
   - **Power & Wakeups**: backoff idle polling, pause hidden UI timers, cut redundant timer/healthcheck churn.
   - **Bugs & Edge Cases**: fix race/TOCTOU, pipe/SIGPIPE, null/bool coercion, truncation, and partial-failure paths.
   - **Security & Secrets**: enforce least-privilege roles/CORS/CSRF/headers, safe path/tar/argv bounds, zero secret exposure.
   - **Memory & Storage**: bound caches/queues/buffers/log rotation, precompile runtime artifacts, vacuum DB growth.
   - **Latest Stable**: align runtimes/containers/CI actions/libraries to current stable releases, dropping unrequested legacy shims.
   Shard local scans (`<=8` files or `<=3,000` lines/child) with identical frozen-contract prefixes for KV-cache efficiency.
2. **Contract-First Parallel Refactor & Tiered Verify**: freeze cross-file contracts up front, dispatch disjoint worker batches, run fast scoped checks (`-q`) per batch, and run one full validation suite per wave.
3. **Strict Pass Token**: emit `ZERO_REMAINING_ISSUES` only when zero reproducible defects or high-impact improvements remain.
4. **Pre-Freeze Regression Sweep & Live Proof**: sweep twin parity, strict type/empty/EOF coercion, validate-all-before-mutate, bounded buffers/KDF, and non-starvation; re-measure live host telemetry when in scope.
5. **Diff-First Converge**: on Round 2+, audit diff-first against `<audited_sha>` until fresh dual audits return `ZERO_REMAINING_ISSUES`.
