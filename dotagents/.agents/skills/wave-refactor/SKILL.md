---
name: wave-refactor
description: Multi-wave audit, refactor, report, and CI delivery. Don't use for small fixes or Q&A.
---

1. **Inventory**: record clean `<audited_sha>` per repo; inventory file lines, `>=60-80L` functions, duplicate helpers, dead code, and container/CI/runtime version refs before proposing edits.
2. **Audit**: run `adversarial-audit` (plus `remote-audit` when active) across all 9 axes.
3. **Batch Refactor**: freeze module split boundaries and backward-compatible facades/re-exports alongside shared contracts; check byte-encoding, syntax, and targeted tests per batch, then run the full per-repo lint/test/build/compose suite on the integrated wave diff.
4. **Converge**: iterate sharded `review` passes and `<48` KB `remote-audit` diff rounds until both emit `ZERO_REMAINING_ISSUES`, re-verifying modified targets.
5. **Report & Deliver**: write a leak-free, unstaged, gitignored root `WAVE_REPORT.md` (prior review severity counts, changes made, root-cause fixes needed, open concerns), close audit threads, commit and push tracked branches per repo, watch CI until green, and start any requested next wave from the new clean `HEAD`.
