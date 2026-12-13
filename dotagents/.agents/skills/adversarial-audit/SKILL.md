---
name: adversarial-audit
description: Iterative multi-round audit loop (security, latency, power, reliability) until zero issues remain; pair with remote-audit for remote/web-app reviews. Don't use for routine single-pass reviews.
---

1. **Freeze & Dual Audit**: pass the full test suite, freeze the working tree, and run two independent read-only audits in parallel against the identical snapshot requiring file/line proof (pair with `remote-audit` when an external/web-app reviewer is requested).
2. **Strict Pass Token**: permit the exact token `ZERO_REMAINING_ISSUES` only when zero reproducible defects exist; forbid outputting that token anywhere when any issue remains.
3. **Fix & Sweep Transitions**: verify findings against live code before editing, sweep sibling OS/lifecycle paths and bidirectional state transitions for the same defect class, and add behavioral regression tests.
4. **Converge**: re-run full verification after edits, refine each round's audit prompt around remaining defect classes, and repeat fresh audits on the unmodified tree until both return `ZERO_REMAINING_ISSUES`.
