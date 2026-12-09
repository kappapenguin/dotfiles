---
trigger: always_on
description: Per-project profile/audit routing and editor-driven worker delegation.
---

- Applies every turn, incl. post-`exit_plan_mode`.
- **Mode**: `<workspace>/.agents/models.local.json` -> `<workspace>/.agents/models.json` -> global `{{profile}}` (`./setup --profile <name>`).
- **Split (`{{profile}}`, audit=`{{audit}}`)**: {{audit.summary}} {{mode.policy}}
- **Channel**:
  - T3 Code: `delegate_task` (`providerInstanceId: "{{worker.provider}}"`; 1-line status before `async`). For `worker-local`, authorize 1-hop delegation ONLY to Tier-2 `executor`. Use `delegate-opencode` `-Loop`/`--loop` when fresh per-iteration context is needed.
  - Antigravity/CLI: `delegate-opencode` skill (`scripts/delegate-opencode.{ps1,sh}`, `-Loop`/`--loop`).
- **Resolved Slots**: Worker {{worker.summary}} | Review {{review.summary}} | Executor {{executor.summary}} | Backups {{fallbacks.summary}} | Forbidden {{forbidden.summary}} | Runtime {{runtime.summary}}
- **Guards**: serialize shared build dirs, serial ports, and GPU VRAM; stricter project-local rules win.
