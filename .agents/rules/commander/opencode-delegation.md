---
trigger: always_on
description: Importance-based split between the Antigravity Orchestrator and OpenCode Go Flash.
---

# OpenCode Delegation

- Applies every turn, including post-`exit_plan_mode` execution turns.
- **Orchestrator (high-importance)**: architecture/design, security-critical or subtle core edits, ambiguous trade-offs, image/UI inspection (`read_file`), final gate, resolving Flash blockers.
- **OpenCode Go (routine/high-volume)**: exploration, implementing settled plans, multi-file edits/refactors, build/test/CLI, `HANDOFF.md`/`README.md`, 1st-pass review.
- **Model**: only `opencode-go/deepseek-v4.1-flash` (`variant`: `t3:default`, `high` for harder/review tasks). `opencode-go/deepseek-v4-pro` is FORBIDDEN. Stuck after 2 attempts -> escalate to the Orchestrator.
- **Channel**: T3 Code -> `orchestrator_capabilities` once/thread, then `delegate_task` (`providerInstanceId: "opencode"`). Outside T3 Code -> `delegate-opencode` skill (`scripts/delegate-opencode.ps1`). If `opencode` is unavailable/disabled -> stop and inform the user.
- **Concurrency**: independent edits -> `isolation: "worktree"`; serialize tasks sharing build dirs, serial ports, or GPU VRAM.
- **Override**: a stricter project-local `AGENTS.md` / `.agents/rules/` wins.
