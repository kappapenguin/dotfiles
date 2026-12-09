---
trigger: always_on
description: Per-project mode selection, start-only Neon audit, and editor-driven autonomous delegation.
---

- Applies every turn, incl. post-`exit_plan_mode` execution.
- **Project Mode**: check `<workspace>/.agents/models.local.json` -> `<workspace>/.agents/models.json` first (fallback: global `{{profile}}` — {{mode.policy}}). If a project has no mode file yet, decide/save `{"active":"deepseek-max"|"local-max"|"auto"}` (plus optional `"verify"`) at start.
- **Start-Only Orchestrator Audit (Neon)**: audit ONCE before launch (direction, acceptance criteria, verify command, isolated branch/worktree, project mode). No mid-run or automatic post-run Neon audit; intervene again only on `LOOP_STATUS: ESCALATE` / 2 consecutive failures, visual `read_file`, or explicit user request.
- **Autonomous Loop from Editor**:
  - **T3 Code**: after start audit, either launch one self-contained `delegate_task` (`target.providerInstanceId: "{{worker.provider}}"`, `isolation: "worktree"`, implement->verify->fix->checkpoint until done) OR invoke `delegate-opencode` `-Loop`/`--loop` when fresh per-iteration context is needed (`local-max`).
  - **Antigravity (AGY)**: after start audit, run `delegate-opencode` skill (`scripts/delegate-opencode.{ps1,sh}` with `-Loop`/`--loop`); auto-reads project `.agents/models[.local].json`.
- **Global Fallback Models** (SSOT: `dotagents/.agents/models.json`; switch via `./setup --profile <name>`):
  - Worker: {{worker.summary}} | Review: {{review.summary}}
  - Backups: {{fallbacks.summary}} | Forbidden: {{forbidden.summary}}
- **Concurrency/Override**: serialize shared build dirs, serial ports, or GPU VRAM; stricter project-local `AGENTS.md`/`.agents/rules/` wins.
