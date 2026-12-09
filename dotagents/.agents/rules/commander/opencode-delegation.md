---
trigger: always_on
description: Importance-based split between Orchestrator and delegated worker.
---

- Applies every turn, incl. post-`exit_plan_mode` execution.
- **Active Profile**: `{{profile}}` — {{mode.policy}}
- **Orchestrator**: initial direction/architecture, security-critical or subtle core edits, ambiguous trade-offs, image/UI `read_file`, final/milestone gate (verify raw outputs/images/diffs, not just worker PASS), resolving worker blockers.
- **Worker**: exploration, settled plans, multi-file edits/refactors, build/test/CLI, `HANDOFF.md`/`README.md`, 1st-pass review.
- **Models** (SSOT: `dotagents/.agents/models.json`, local override: `${XDG_CONFIG_HOME:-~/.config}/dotagents/models.local.json`; switch via `./setup --profile <name>`):
  - Worker: {{worker.summary}}
  - Review: {{review.summary}}
  - Backups (only if primary pool unavailable; report downgrade): {{fallbacks.summary}}
  - Forbidden (stuck after 2 attempts -> Orchestrator): {{forbidden.summary}}
- **Channel**: T3 Code -> `delegate_task` (`target.providerInstanceId: "{{worker.provider}}"`, emit 1-line status before `async` wait); else `delegate-opencode` skill (`scripts/delegate-opencode.{ps1,sh}`); if unavailable -> stop.
- **Concurrency/Override**: serialize shared build dirs, serial ports, or GPU VRAM; stricter project-local `AGENTS.md`/`.agents/rules/` wins.
