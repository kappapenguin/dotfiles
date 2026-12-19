---
name: app-handoff
description: File-based handoff with a local desktop AI app via .handoff/task.md (reviews, design, and edits). Don't use for local-only reviews or routine Q&A.
---

1. **Prepare**: update `.handoff/session.md`, freeze `<audited_sha>`, leak-scan `.handoff/`, and converge local `review` to 0 before full-repo handoff.
2. **Write `.handoff/task.md`**: overwrite with target root, `<audited_sha>`, edit permissions, output contract, and `<!-- PENDING -->` under `## Result`. Reviews follow `adversarial-audit`. Under `## Result`: `>=1` defect => findings + next-fix prompt (no `ZERO_REMAINING_ISSUES`); 0 => standalone `ZERO_REMAINING_ISSUES` right before final-line `<!-- DONE -->`.
3. **Trigger & Wait**: give the user a trigger or bounded schedule prompt (`<!-- PENDING -->` -> `<!-- IN_PROGRESS -->` -> `<!-- DONE -->`) and watch `<!-- DONE -->`.
4. **4-Stage Convergence**:
   - **Stage 1**: initial full-repo audit (at 0, jump to Stage 4).
   - **Stage 2**: diff + direct callers/callees/twins/contracts loop to 0.
   - **Stage 3**: full-repo convergence audit (findings => Stage 2; 0 => write `<!-- COMPLETE -->` to stop schedules, prompt Stage 4).
   - **Stage 4**: fresh-chat zero-context full-repo gate (findings => Stage 2; 0 => done).
