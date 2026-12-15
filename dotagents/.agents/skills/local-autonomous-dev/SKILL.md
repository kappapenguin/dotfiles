---
name: local-autonomous-dev
description: Opt-in 100% local autonomous dev loop (plan, implement, verify, adversarial review). Don't use for default cloud sessions or one-off Q&A.
---

1. **Shard & Freeze Contract**: record clean `<base_sha>` (`git rev-parse HEAD`), map large codebases via `glob`/`grep` and line-range reads (`<=200` lines), shard `>8`-file/`>3,000`-line work by subsystem, and freeze `<=6`-file batch contracts (paths, `<80`-line functions, encoding rules, verification commands).
2. **Implement (`local-coder`)**: delegate one frozen batch contract per call; confirm real file edits via `git diff --stat` (reject empty-diff hallucinated completions).
3. **Verify**: run repo validation and tests to exit code `0` before review.
4. **Adversarial Review (`local-reviewer`)**: run read-only 9-axis diff-first audit against `<base_sha>`; accept only reproducible `[P0]`–`[P2]` findings with file:line proof and add regression tests on fix.
5. **Converge & Guard**: stop on `ZERO_REMAINING_ISSUES` with green verification; hard-stop on 2 consecutive identical failures, destructive/ambiguous changes, or round 5 with logs and 2–3 options.
