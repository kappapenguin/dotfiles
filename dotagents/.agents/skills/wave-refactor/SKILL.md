---
name: wave-refactor
description: Multi-wave audit, refactor, report, and CI delivery. Don't use for small fixes or Q&A.
---

1. **Inventory**: record clean `<audited_sha>` per repo; inventory file lines, `>=80L` functions, duplicate helpers, dead code, and container/CI/runtime version refs before proposing edits.
2. **Audit**: run full-repo `adversarial-audit` (plus `app-handoff` via `.handoff/task.md` when active) across all 9 axes.
3. **Batch Refactor**: freeze module split boundaries and backward-compatible facades/re-exports alongside shared contracts; check byte-encoding, syntax, and targeted tests per batch, then run the full per-repo lint/test/build/compose suite on the integrated wave diff.
4. **Converge**: run local fresh context-free full-repo `review` passes to 0 findings with standalone final-line `ZERO_REMAINING_ISSUES`; when `app-handoff` is active, complete its 4-stage convergence flow to 0 findings before advancing, re-verifying modified targets.
5. **Report & Deliver**: write a leak-free, unstaged `.reports/wave-report.md` (exclude `.handoff/` and `.reports/` via `.git/info/exclude`, never mutate tracked `.gitignore`; place tracked project docs under `docs/`; include prior review severity counts, changes made, root-cause fixes needed, open concerns), commit and push tracked branches per repo when delivery/push is requested, watch CI until green, and start any requested next wave from the new clean `HEAD`.
