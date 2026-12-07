---
name: delegate-opencode
description: Delegates investigation, implementation, testing, and CLI work to OpenCode Go Flash from T3 Code or standalone editors. Don't use when already running inside an OpenCode worker session.
---

# Delegate to OpenCode Go

- **T3 Code target**: `target: { providerInstanceId: "opencode", model: "opencode-go/deepseek-v4.1-flash", options: { variant: "t3:default" | "high" } }` — never `deepseek-v4-pro`.
- **Outside T3 Code**: `./scripts/delegate-opencode.ps1 -SpecFile <path>` (also `-Prompt`, `-DryRun`, `-Help`).
- **Visual QA handoff**: workers must return workspace-relative image paths (T3 Code handoff drops image attachments) so the Orchestrator inspects them with `read_file`.
- Models: [models.md](./references/models.md).
