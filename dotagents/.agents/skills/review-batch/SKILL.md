---
name: review-batch
description: Milestone batch review via a fresh delegated reviewer. Don't use for minor edits, planning, or inside a worker.
---

- Run per milestone/feature batch (not per minor edit): launch a fresh `delegate_task` with `role: "review"` using the project/active profile's `review` slot (`<workspace>/.agents/models[.local].json` -> `dotagents/.agents/models.json`).
- If `review.model` is `auto` or unset, call `orchestrator_capabilities` once and pick the best available review model (preferring `review.provider` and `review.variant` when supported).
- With start-only Neon audit, keep 1st-pass review in the delegated reviewer; escalate to Orchestrator (Neon) only on high-severity security/data-loss, architectural, public-API/schema, visual/UI findings, or explicit user review request.
