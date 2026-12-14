---
name: adversarial-audit
description: Multi-round audit + refactor loop (speed, power, bugs, security, memory, storage, code quality) until zero issues remain. Don't use for routine reviews.
---

1. **Freeze & Dual Audit**: freeze the passing tree and run two independent read-only audits across all 7 axes (speed, power, bugs, security, memory, storage, code quality/refactoring) requiring file/line proof (pair with `remote-audit` for external reviewers).
2. **Refactor & Verify**: batch structural refactoring, dead-code removal, and fixes without duplicating logic; re-run full validation/tests after each batch.
3. **Strict Pass Token**: emit `ZERO_REMAINING_ISSUES` only when zero reproducible defects or high-impact improvements remain.
4. **Sweep & Live Proof**: sweep sibling OS/lifecycle paths and bidirectional state transitions for each verified defect class; when runtime hosts are in scope, deploy and re-measure live telemetry before re-auditing.
5. **Converge**: refine each round's prompt around remaining gaps and repeat fresh audits on the unmodified tree until both return `ZERO_REMAINING_ISSUES`.
