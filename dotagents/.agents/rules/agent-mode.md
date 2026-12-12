---
trigger: always_on
description: Default slot delegation, milestone review, and config ownership.
---

- **Default workflow**: use the shared default configuration only (no project-local agent config overrides); follow non-default workflows only when explicitly requested per prompt.
- **Delegation**: follow `mode_policy` and configured `worker` / `review` slots; child tasks do not re-delegate.
- **Review**: run a fresh `review`-slot check for intermediate batches; keep data-loss and API/schema decisions with the orchestrator, and evaluate final diffs/hygiene directly without subagents before push or completion.
- **Ownership**: never create or edit `models.json` or `mcp.json` unless explicitly asked; stop and ask if chat instructions conflict with configured slots.
