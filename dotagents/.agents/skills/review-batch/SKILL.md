---
name: review-batch
description: Milestone batch review via a fresh OpenCode Flash reviewer. Don't use for minor edits, planning, or inside an OpenCode worker.
---

- Run per milestone/feature batch (not per minor edit): launch a fresh `delegate_task` with `target: { providerInstanceId: "opencode", model: "opencode-go/deepseek-v4.1-flash", options: { variant: "high" } }`, `role: "review"`.
- Escalate to Orchestrator only for high-severity security/data-loss, architectural, or visual/UI findings.
