---
name: review-batch
description: Milestone batch review via a fresh delegated reviewer. Don't use for minor edits, planning, or inside a worker.
---

- Run per milestone/feature batch (not per minor edit): launch a fresh `delegate_task` with `role: "review"` using the active profile's `review` slot from `dotagents/.agents/models.json` (with `${XDG_CONFIG_HOME:-~/.config}/dotagents/models.local.json` override; expanded in `opencode-delegation` rule).
- If `review.model` is `auto` or unset, call `orchestrator_capabilities` once and pick the best available review model (preferring `review.provider` and `review.variant` when supported).
- Escalate to Orchestrator before anything fatal for high-severity security/data-loss, architectural, public-API/schema, or visual/UI findings, or after unattended recursive loop checkpoints.
