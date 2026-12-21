---
name: adversarial-audit
description: 9-axis audit/refactor loop to zero issues. Don't use for routine reviews.
---

1. **Initial Full-Repo Audit**: freeze passing `<audited_sha>` and run one context-free read-only full-repo audit (`<=4` shards via one thin `low` dispatcher when `>=3` + contract check on large non-local repos; ignore `.handoff/`, `.reports/`, and `.secrets/`). Strip intent, rationale, history, prior findings, and claimed tests; report `<=8` verified `[P0]`-`[P2]` `file:line` findings/round (no `[P3]`). Forbid `ZERO_REMAINING_ISSUES` while findings remain; emit it alone on the final line only at 0 (if 0 on round 1, jump to Step 3's 2nd gate).
   - Axes: Decomposition (`<80`L) / Deduplication (`.sh`/`.ps1`, producer/consumer, sync/validate, API/MCP/CLI twins) / Dead Code / Speed & Latency / Power & Wakeups / Bugs & Edge Cases (BOM/EOL rules) / Security & Secrets (zero secrets or machine-local paths) / Memory & Storage / Latest Stable & Tests.
2. **Diff + Impact Loop**: refactor by contract, re-run checks, and iterate context-free 9-axis passes on changed files + direct callers/callees/twins/contracts (`<=8` findings/round) to 0.
3. **Dual Full-Repo Gate**: pass one fresh context-free full-repo audit (on findings, return to Step 2), then a 2nd independent fresh full-repo gate. Finish only when both emit 0 findings and standalone final-line `ZERO_REMAINING_ISSUES` on the updated SHA.
