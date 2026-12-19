---
name: adversarial-audit
description: 9-axis audit/refactor loop to zero issues. Don't use for routine reviews.
---

1. **Initial Full-Repo 9-Axis Audit**: freeze passing `<audited_sha>` and run one context-free read-only full-repo audit (`<=4` parallel boundary shards + contract check on large non-local repos; ignore `.handoff/` and `.reports/`). Strip intent, rationale, scope, history, prior findings, and claimed tests; use search/outline-first `<=200`L reads (no bulk test reads; audit validators/CI for enforced mechanical checks; `<=8` verified `[P0]`-`[P2]` `file:line` findings/round, no `[P3]`). Forbid `ZERO_REMAINING_ISSUES` if any finding exists; emit it alone on the final line only at 0 (if 0 on round 1, jump to Step 3's 2nd gate):
   - **Decomposition**: compatible facades over monoliths; functions `<80L`.
   - **Deduplication**: single contract across `.sh`/`.ps1`, producer/consumer, sync/validate, and API/MCP/CLI twins.
   - **Dead Code**: prune unreachable branches, unused helpers, and unrequested shims.
   - **Speed & Latency**: cut serial I/O, redundant subprocesses, and cache invalidation.
   - **Power & Wakeups**: eliminate idle polling, hidden timers, and orphan daemons.
   - **Bugs & Edge Cases**: race/TOCTOU, pipe/SIGPIPE, BOM/EOL rules, strict `bool`/null/empty/EOF handling, partial-failure rollback, and `OS`/ACL subprocess errors.
   - **Security & Secrets**: untrusted input/path/symlink bounds; zero secrets or machine-local paths.
   - **Memory & Storage**: bounded reads/streams/caches/backups.
   - **Latest Stable & Tests**: current stable runtimes/CI/deps; regression tests on critical boundaries.
2. **Refactor & Impact Loop**: apply contract-first batch refactors, sweep twin/type/buffer/error invariants, re-run checks, and iterate fast context-free 9-axis passes on changed files + direct callers/callees/twins/contracts (`<=8` findings/round) to 0.
3. **Dual Full-Repo Gate**: clarify non-issues in-repo, pass one fresh context-free full-repo 9-axis audit (on findings, fix and return to Step 2), then pass one independent 2nd fresh full-repo 9-axis gate; finish only when both emit 0 findings and standalone final-line `ZERO_REMAINING_ISSUES` on the updated SHA.
