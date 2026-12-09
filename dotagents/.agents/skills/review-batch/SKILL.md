---
name: review-batch
description: Milestone batch review via a fresh delegated reviewer. Don't use for minor edits, planning, or inside a worker.
---

- Run per milestone/feature batch (not per minor edit): launch a fresh `delegate_task` with `role: "review"` using the project/active profile's `review` slot (`<workspace>/.agents/models[.local].json` -> `dotagents/.agents/models.json`).
- If `review.model` is `auto` or unset, call `orchestrator_capabilities` once and pick the best available review model (preferring `review.provider` and `review.variant` when supported).
- Escalate to Orchestrator for high-severity security/data-loss, architectural, public-API/schema, or visual/UI findings (`default` keeps final gate in Orchestrator; `deepseek-max`/`local-max` use start-only Neon audit unless escalated or requested).
