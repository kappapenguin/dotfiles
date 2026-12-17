---
name: wave-refactor
description: Multi-wave audit, refactor, report, and CI delivery. Don't use for small fixes or Q&A.
---

1. **Inventory**: record clean `<audited_sha>` per repo; inventory file lines, `>=80L` functions, duplicate helpers, dead code, and container/CI/runtime version refs before proposing edits.
2. **Audit**: run full-repo `adversarial-audit` (plus `remote-audit` when active) across all 9 axes.
3. **Batch Refactor**: freeze module split boundaries and backward-compatible facades/re-exports alongside shared contracts; check byte-encoding, syntax, and targeted tests per batch, then run the full per-repo lint/test/build/compose suite on the integrated wave diff.
4. **Converge**: iterate fresh context-free full-repo `review` passes and `remote-audit` rounds at the same fixed bar (no author intent, scope limits, diff-only framing, prior-round context, verification claims, or per-round depth shifts) until local audits and a fresh zero-context `remote-audit` final gate both return 0 findings and standalone final-line `ZERO_REMAINING_ISSUES` before advancing to the next stage, re-verifying modified targets.
5. **Report & Deliver**: write a leak-free, unstaged root `WAVE_REPORT.md` (exclude via `.git/info/exclude`, never mutate tracked `.gitignore`; include prior review severity counts, changes made, root-cause fixes needed, open concerns), close audit threads, commit and push tracked branches per repo when delivery/push is requested, watch CI until green, and start any requested next wave from the new clean `HEAD`.
