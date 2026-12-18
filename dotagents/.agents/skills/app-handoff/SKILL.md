---
name: app-handoff
description: File-based handoff with a local desktop AI app via .handoff/task.md (reviews, design, and edits). Don't use for local-only reviews or routine Q&A.
---

1. **Prepare**: exclude `.handoff/` and `.reports/` via `.git/info/exclude` (never mutate tracked `.gitignore` or stage them), update `.handoff/session.md`, freeze passing `<audited_sha>`, and leak-scan `.handoff/`. For full-repo reviews, pre-converge fast parallel worker 1st-pass reviews to 0 defects first.
2. **Write `.handoff/task.md`**: overwrite with target root, `<audited_sha>`, explicit edit permissions, output contract, and `<!-- PENDING -->` under `## Result`.
   - For reviews, use the 9-axis bar (`adversarial-audit`) with zero author intent, rationale, history, prior findings, or claimed test results, plus search-first targeted reads (no bulk test reads; audit validators/CI instead of manually scanning mechanical rules; cap at 8 verified `[P0]`-`[P2]` defects per round).
   - Output under `## Result`: if `>=1` defect, list `[P0]`-`[P2]` `file:line` findings + next-fix prompt and forbid `ZERO_REMAINING_ISSUES`; if 0 defects, emit standalone `ZERO_REMAINING_ISSUES` immediately before final-line `<!-- DONE -->`.
3. **Trigger Manually & Auto-Wait**: give the user a short copy-paste trigger or optional bounded app-side schedule prompt (never automate third-party AI UIs; app locks `<!-- PENDING -->` -> `<!-- IN_PROGRESS -->` on start and writes `<!-- DONE -->` on finish) and run a lightweight background file watcher on `<!-- DONE -->` to auto-resume.
4. **4-Stage Review Convergence**:
   - **Stage 1 (Initial Full)**: full-repo 9-axis audit (if 0 findings, jump to Stage 4).
   - **Stage 2 (Diff + Impact Loop)**: after fixing defects and running full checks, run fast intermediate rounds scoped to modified files plus direct callers/callees/contracts until 0 findings (bounded app-side scheduled runs may share thread context here).
   - **Stage 3 (Convergence Full)**: run a full-repo 9-axis audit; if any defect surfaces, fix and return to Stage 2. When 0 findings return, write `<!-- COMPLETE -->` to stop any active schedule and prompt for Stage 4.
   - **Stage 4 (Double-Check Gate)**: run one fresh-chat zero-context full-repo double-check gate (if any defect surfaces, fix and return to Stage 2); finish only at 0 findings.
