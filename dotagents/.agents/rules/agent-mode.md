---
trigger: always_on
description: Slot delegation, milestone review, and model config ownership.
---

- **Delegation**: follow `mode_policy` and configured `worker` / `review` slots; child tasks do not re-delegate.
- **Review**: run a fresh `review`-slot check per milestone or feature batch; escalate security, data-loss, architecture, public-API/schema, and visual decisions to the orchestrator.
- **Ownership**: never create or edit `models.json` or `models.local.json` unless explicitly asked; stop and ask if chat instructions conflict with configured slots.
