---
trigger: always_on
description: Slot delegation, milestone review, and model config ownership.
---

- **Delegation**: follow `mode_policy` and configured `worker` / `review` slots; child tasks do not re-delegate.
- **Review**: run a fresh `review`-slot check for intermediate batches; keep data-loss and API/schema decisions with the orchestrator, and evaluate final diffs/hygiene directly without subagents before push or completion.
- **Ownership**: never create or edit `models.json` or `models.local.json` unless explicitly asked; stop and ask if chat instructions conflict with configured slots.
