---
trigger: always_on
description: Default slot delegation, milestone review, and config ownership.
---

- **Default workflow**: use the shared default config only (no project-local overrides); follow non-default workflows only when explicitly requested.
- **Delegation**: follow `mode_policy` and configured `worker` / `review` slots; child tasks never re-delegate.
- **Review**: run a fresh `review`-slot check per intermediate batch; orchestrator owns data-loss/API/schema decisions and evaluates final diffs/hygiene directly before push or completion.
- **Ownership**: never create or edit `models.json` or `mcp.json` unless explicitly asked; stop and ask if chat instructions conflict with configured slots.
