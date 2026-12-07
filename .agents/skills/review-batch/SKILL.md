---
name: review-batch
description: Runs token-efficient batch code and milestone reviews with a fresh OpenCode Flash reviewer before Orchestrator sign-off. Don't use for tiny single-line formatting checks or initial task planning.
---

# Batch Review

- Launch a **fresh** `delegate_task` (`providerInstanceId: "opencode"`, `model: "opencode-go/deepseek-v4.1-flash"`, `options: { variant: "high" }`, `role: "review"`); never reuse the implementation thread.
- Pass `git diff --stat`, the diff or paths, intent, and test outputs.
- Escalate to the Orchestrator only for high-severity security/data-loss, architectural, or visual/UI findings.
