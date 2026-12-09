---
trigger: always_on
description: Composable per-project profile, audit level, and editor-driven autonomous delegation.
---

- Applies every turn, incl. post-`exit_plan_mode` execution.
- **Project Mode**: check `<workspace>/.agents/models.local.json` -> `<workspace>/.agents/models.json` first (`active`: `default` | `worker-max` | `local-max` | `auto`; optional `audit`, `verify`, `runtime`, or slot overrides). Fallback: global `{{profile}}`.
- **Active Split (`{{profile}}`, audit=`{{audit}}`)**: {{audit.summary}} {{mode.policy}}
- **Channel & Autonomous Loop**:
  - **T3 Code**: `delegate_task` (`target.providerInstanceId: "{{worker.provider}}"`, emit 1-line status before `async` wait). For autonomous loops, launch one self-contained `delegate_task` (`isolation: "worktree"`) or `delegate-opencode` `-Loop`/`--loop` when fresh per-iteration context is needed.
  - **Antigravity**: `delegate-opencode` skill (`scripts/delegate-opencode.{ps1,sh}`, add `-Loop`/`--loop` for unattended completion); auto-reads project `.agents/models[.local].json`.
- **Models & Runtime** (SSOT: `dotagents/.agents/models.json`; `./setup --profile <name>`):
  - Worker: {{worker.summary}} | Review: {{review.summary}}
  - Backups: {{fallbacks.summary}} | Forbidden: {{forbidden.summary}}
  - Runtime auto-start: {{runtime.summary}}
- **Concurrency/Override**: serialize shared build dirs, serial ports, or GPU VRAM; stricter project-local rules win.
