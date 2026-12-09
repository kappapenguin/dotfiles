---
trigger: always_on
description: Balanced delegation flow plus per-project deepseek-max / local-max autonomous modes.
---

- Applies every turn, incl. post-`exit_plan_mode` execution.
- **Project Mode**: check `<workspace>/.agents/models.local.json` -> `<workspace>/.agents/models.json` first (`default`, `deepseek-max`, `local-max`, `auto`; optional `"verify"`). If absent, use global `{{profile}}` (or save per-project mode at start when choosing an added mode).
- **Active Split (`{{profile}}`)**: {{mode.policy}}
- **Channel & Autonomous Loop**:
  - **T3 Code**: `delegate_task` (`target.providerInstanceId: "{{worker.provider}}"`, emit 1-line status before `async` wait). For `deepseek-max`/`local-max` loops, launch one self-contained `delegate_task` (`isolation: "worktree"`) or `delegate-opencode` `-Loop`/`--loop` (fresh per-iteration context for `local-max`).
  - **Antigravity**: `delegate-opencode` skill (`scripts/delegate-opencode.{ps1,sh}`, add `-Loop`/`--loop` for unattended completion); auto-reads project `.agents/models[.local].json`.
- **Models & Local Auto-Start** (SSOT: `dotagents/.agents/models.json`; `./setup --profile <name>`):
  - Worker: {{worker.summary}} | Review: {{review.summary}}
  - Backups: {{fallbacks.summary}} | Forbidden: {{forbidden.summary}}
  - Before `strata/<id>`, if `127.0.0.1:8080/health` is down, auto-start via `strata runtime start --profile <id> --wait 180`.
- **Concurrency/Override**: serialize shared build dirs, serial ports, or GPU VRAM; stricter project-local rules win.
