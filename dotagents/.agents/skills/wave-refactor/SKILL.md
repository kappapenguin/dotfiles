---
name: wave-refactor
description: Multi-wave audit, refactor, report, and CI delivery. Don't use for small fixes or Q&A.
---

1. **Inventory**: record clean `<audited_sha>` per repo; measure file lines, `>=80L` functions, duplicate helpers, dead code, and runtime/CI version refs via scripted/outline scans (no bulk file reads).
2. **Audit**: run `adversarial-audit` (plus `app-handoff` via `.handoff/task.md` when active).
3. **Batch Refactor**: freeze split boundaries, compatible facades, and shared contracts; verify byte-encoding, syntax, and targeted tests per batch, then run the full lint/test/build suite once on the integrated wave diff.
4. **Converge**: converge `diff + direct callers/callees/twins/contracts` rounds to 0, then pass the fresh context-free full-repo `adversarial-audit` dual gate (and `app-handoff` 4-stage gate when active) to 0 findings + standalone final-line `ZERO_REMAINING_ISSUES`, re-verifying modified targets.
5. **Report & Deliver**: write leak-free, unstaged `.reports/wave-report.md` (severity counts, root-cause fixes, open concerns); when push is requested, commit/push tracked branches, verify green CI, and start any next wave from clean `HEAD`.
