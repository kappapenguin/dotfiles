---
trigger: always_on
description: Per-project mode selection, start-only Neon audit, and editor-driven autonomous delegation.
---

- Applies every turn, incl. post-`exit_plan_mode` execution.
- **Project Mode**: read `<workspace>/.agents/models.local.json` -> `<workspace>/.agents/models.json` (fallback: global `{{profile}}` — {{mode.policy}}). If absent, set `{"active":"deepseek-max"|"local-max"|"auto"}` (+ optional `"verify"`) at start.
- **Start-Only Audit (Neon)**: audit ONCE before launch (goal, acceptance criteria, verify command, isolated branch/worktree, project mode). No mid-run or auto post-run Neon audit; return only on `LOOP_STATUS: ESCALATE` / 2 consecutive failures, visual `read_file`, or explicit user request.
- **Editor Autonomous Loop**:
  - **T3 Code**: launch one self-contained `delegate_task` (`target.providerInstanceId: "{{worker.provider}}"`, `isolation: "worktree"`) or `delegate-opencode` `-Loop`/`--loop` when fresh per-iteration context is needed (`local-max`).
  - **Antigravity**: run `delegate-opencode` (`scripts/delegate-opencode.{ps1,sh} -Loop`/`--loop`); auto-reads project `.agents/models[.local].json`.
- **Auto-Start & Models** (SSOT: `dotagents/.agents/models.json`; `./setup --profile <name>`):
  - Worker: {{worker.summary}} | Review: {{review.summary}}
  - Backups: {{fallbacks.summary}} | Forbidden: {{forbidden.summary}}
  - Before `strata/<id>`, if `127.0.0.1:8080/health` is down, auto-start via `strata runtime start --profile <id> --wait 180`.
- **Concurrency/Override**: serialize shared build dirs, serial ports, or GPU VRAM; stricter project-local rules win.
