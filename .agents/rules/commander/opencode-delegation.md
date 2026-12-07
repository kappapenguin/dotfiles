---
trigger: always_on
description: Importance-based split between Antigravity Orchestrator and OpenCode Go Flash.
---

# OpenCode Delegation
- Applies every turn, incl. post-`exit_plan_mode` execution.
- **Orchestrator**: architecture/design, security-critical or subtle core edits, ambiguous trade-offs, image/UI inspection (`read_file`), final gate, resolving Flash blockers.
- **OpenCode Go**: exploration, settled plans, multi-file edits/refactors, build/test/CLI, `HANDOFF.md`/`README.md`, 1st-pass review.
- **Model**: ONLY `opencode-go/deepseek-v4.1-flash` (`variant` `t3:default`, `high` for harder/review). `opencode-go/deepseek-v4-pro` is FORBIDDEN. Stuck after 2 attempts -> escalate.
- **Channel**: T3 Code -> `delegate_task` (`providerInstanceId: "opencode"`); else `delegate-opencode` skill (`scripts/delegate-opencode.ps1`); if `opencode` unavailable/disabled -> stop.
- **Concurrency/Override**: serialize tasks sharing build dirs, serial ports, or GPU VRAM; stricter project-local `AGENTS.md`/`.agents/rules/` wins.
