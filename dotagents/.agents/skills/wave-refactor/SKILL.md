---
name: wave-refactor
description: Multi-wave audit, refactor, report, and CI delivery. Don't use for small fixes or Q&A.
---

1. **Inventory**: record clean `<audited_sha>` per repo; scan file lines, `>=80`L functions, duplicate helpers, dead code, and runtime/CI version refs via scripts/outlines.
2. **Audit**: run `adversarial-audit` (plus `app-handoff` via `.handoff/task.md` when active).
3. **Batch Refactor**: freeze boundaries and contracts; for `>=3` parallel workers, never spawn them directly from main—write `.handoff/contract.md` (`<=60`L) once and spawn one thin `low` dispatcher (authorize child fan-out, zero repo reads/edits, one `<=15`L/worker summary). Verify each batch, then run the full check once on the integrated wave diff.
4. **Converge**: converge diff + direct callers/callees/twins/contracts to 0, then pass the `adversarial-audit` dual gate (and `app-handoff` 4-stage gate when active) to standalone final-line `ZERO_REMAINING_ISSUES`.
5. **Report & Deliver**: write `.reports/wave-report.md` (severity counts, root-cause fixes, open concerns); when push is requested, commit/push and verify CI.
