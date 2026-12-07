---
name: delegate-opencode
description: Delegates routine coding, exploration, testing, and CLI work to OpenCode Go Flash. Don't use inside an OpenCode worker.
---

# Delegate to OpenCode Go

- **T3 Code target**: `{ providerInstanceId: "opencode", model: "opencode-go/deepseek-v4.1-flash", options: { variant: "t3:default" | "high" } }` - never `deepseek-v4-pro`.
- **Outside T3 Code**: `./scripts/delegate-opencode.ps1 -SpecFile <path>` (also `-Prompt`, `-DryRun`, `-Help`).
- **Visual QA handoff**: workers return workspace-relative image paths (T3 Code handoff drops image attachments) so the Orchestrator inspects them with `read_file`.
- **Async wait UX**: before ending a turn to wait on an `async` delegate, emit a 1-line progress note so the thread does not look stalled.

## Model Routing

| Role | Model | Notes |
| --- | --- | --- |
| Primary worker | `opencode-go/deepseek-v4.1-flash` | `t3:default`, `high` for harder/review work |
| Forbidden | `opencode-go/deepseek-v4-pro` | never use |
| Zero-cost backup | `opencode/deepseek-v4.1-flash-free` | when the paid pool is unavailable |
| Local backup | `llama_server` Gemma 4 | `hf.co/unsloth/gemma-4-26B-A4B-it-GGUF:UD-IQ4_XS`, `gemma4:31b`, `gemma4:12b` (serialize GPU VRAM) |
| Commander | `Orchestrator (Neon)` | architecture, security, visual QA, final gate |
