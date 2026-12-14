---
name: adversarial-audit
description: Iterative multi-round audit loop (security, latency, power, reliability) until zero issues remain. Don't use for routine single-pass reviews.
---

1. **Freeze & Dual Audit**: freeze the passing tree and run two independent read-only audits in parallel against the identical snapshot requiring file/line proof (pair with `remote-audit` for external/web-app reviewers).
2. **Strict Pass Token**: emit `ZERO_REMAINING_ISSUES` only when zero reproducible defects remain.
3. **Sweep & Live Proof**: sweep sibling OS/lifecycle paths and bidirectional state transitions for each verified defect class; when runtime hosts are in scope, deploy and re-measure live telemetry before re-auditing.
4. **Converge**: refine each round's prompt around remaining gaps and repeat fresh audits on the unmodified tree until both return `ZERO_REMAINING_ISSUES`.
