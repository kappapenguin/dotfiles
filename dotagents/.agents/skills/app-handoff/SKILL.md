---
name: app-handoff
description: File-based handoff with a local desktop AI app via .handoff/task.md (reviews, design, and edits). Don't use for local-only reviews or routine Q&A.
---

1. **Prepare**: update `.handoff/session.md`, freeze passing `<audited_sha>`, leak-scan `.handoff/`, and pre-converge fast local `review` passes to 0 defects before full-repo handoff.
2. **Write `.handoff/task.md`**: overwrite with target root, `<audited_sha>`, explicit edit permissions, output contract, and `<!-- PENDING -->` under `## Result`.
   - Reviews use the `adversarial-audit` 9-axis bar (zero intent/rationale/history/prior findings/claimed tests; search/outline-first reads, no bulk test reads, audit validators/CI for enforced mechanical checks, `<=8` `[P0]`-`[P2]` `file:line` findings/round).
   - Under `## Result`: if `>=1` defect, emit findings + next-fix prompt and forbid `ZERO_REMAINING_ISSUES`; if 0, emit standalone `ZERO_REMAINING_ISSUES` immediately before final-line `<!-- DONE -->`.
3. **Trigger & Wait**: give the user a short trigger or bounded app-side schedule prompt (app transitions `<!-- PENDING -->` -> `<!-- IN_PROGRESS -->` -> `<!-- DONE -->`) and watch `<!-- DONE -->` via a lightweight file watcher.
4. **4-Stage Convergence**:
   - **Stage 1 (Initial Full)**: full-repo 9-axis audit (at 0, jump to Stage 4).
   - **Stage 2 (Diff + Impact Loop)**: after fixes + checks, scope rounds to changed files + direct callers/callees/twins/contracts until 0.
   - **Stage 3 (Convergence Full)**: full-repo 9-axis audit (on findings, return to Stage 2; at 0, write `<!-- COMPLETE -->` to stop schedules and prompt Stage 4).
   - **Stage 4 (Double-Check Gate)**: one fresh-chat zero-context full-repo gate (on findings, return to Stage 2; finish at 0).
