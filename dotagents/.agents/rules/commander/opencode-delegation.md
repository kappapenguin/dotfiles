---
trigger: always_on
description: Importance-based split between Orchestrator and OpenCode Go Flash.
---

- Applies every turn, incl. post-`exit_plan_mode` execution.
- **Orchestrator**: architecture/design, security-critical or subtle core edits, ambiguous trade-offs, image/UI `read_file`, final gate (verify raw outputs/images/diffs, not just worker PASS), resolving worker blockers.
- **OpenCode Go**: exploration, settled plans, multi-file edits/refactors, build/test/CLI, `HANDOFF.md`/`README.md`, 1st-pass review.
- **Model**: ONLY `opencode-go/deepseek-v4.1-flash` (`variant`: `t3:default`, `high` for harder/review). `opencode-go/deepseek-v4-pro` is FORBIDDEN (stuck after 2 attempts -> Orchestrator).
- **Channel**: T3 Code -> `delegate_task` (`target.providerInstanceId: "opencode"`, emit 1-line status before `async` wait); else `delegate-opencode` skill (`scripts/delegate-opencode.{ps1,sh}`); if `opencode` unavailable -> stop.
- **Concurrency/Override**: serialize shared build dirs, serial ports, or GPU VRAM; stricter project-local `AGENTS.md`/`.agents/rules/` wins.
