---
name: review-batch
description: Milestone batch review via a fresh delegated reviewer. Don't use for minor edits, planning, or inside a worker.
---

- Run per milestone/feature batch: launch a fresh `delegate_task` (`role: "review"`) using the resolved profile's `review` slot (`<workspace>/.agents/models[.local].json` -> `dotagents/.agents/models.json`).
- If `review.model` is `auto`/unset, pick the best available review model via `orchestrator_capabilities`.
- Escalate to Orchestrator for high-severity security/data-loss, architectural, public-API/schema, or visual/UI findings (under `audit: "start-only"`, only on blockers or explicit user request).
