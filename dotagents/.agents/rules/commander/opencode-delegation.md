---
trigger: always_on
description: Composable per-project profile, audit level, 2-tier worker-local, and autonomous delegation.
---

- Applies every turn, incl. post-`exit_plan_mode` execution.
- **Project Mode**: check `<workspace>/.agents/models.local.json` -> `<workspace>/.agents/models.json` first (`active`: `default` | `worker-max` | `local-max` | `worker-local` | `auto`; optional `audit`, `verify`, `runtime`, `executor`, or slot overrides). Fallback: global `{{profile}}`.
- **Active Split (`{{profile}}`, audit=`{{audit}}`)**: {{audit.summary}} {{mode.policy}}
- **Channel & Autonomous Loop**:
  - **T3 Code**: `delegate_task` (`target.providerInstanceId: "{{worker.provider}}"`, emit 1-line status before `async` wait). For `worker-local`, explicitly authorize Tier-1 `worker` to delegate 1 hop ONLY to Tier-2 `executor` (leaf MUST NOT re-delegate). For fresh per-iteration context, use `delegate-opencode` `-Loop`/`--loop`.
  - **Antigravity**: `delegate-opencode` (`scripts/delegate-opencode.{ps1,sh}`, add `-Loop`/`--loop`); auto-reads project `.agents/models[.local].json`.
- **Models & Runtime** (SSOT: `dotagents/.agents/models.json`; `./setup --profile <name>`):
  - Worker: {{worker.summary}} | Review: {{review.summary}} | Executor: {{executor.summary}}
  - Backups: {{fallbacks.summary}} | Forbidden: {{forbidden.summary}}
  - Runtime auto-start: {{runtime.summary}}
- **Concurrency/Override**: serialize shared build dirs, serial ports, or GPU VRAM; stricter project-local rules win.
