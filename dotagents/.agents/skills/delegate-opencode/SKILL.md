---
name: delegate-opencode
description: Standalone OpenCode CLI wrapper, backup model IDs, and visual handoff rules. Don't use inside an OpenCode worker.
---

- **Outside T3 Code**: `./scripts/delegate-opencode.ps1 -SpecFile <path>` (Windows) or `./scripts/delegate-opencode.sh -f <path>` (Linux/macOS); both accept prompt, dry-run, help flags.
- **Visual QA**: T3 Code handoff drops image attachments; require workers to return workspace-relative image paths for Orchestrator `read_file`.
- **Backups** (only when paid `opencode-go` pool is unavailable; report downgrade):
  - Free cloud: `opencode/deepseek-v4.1-flash-free`
  - Local `llama_server` (serialize GPU VRAM): `hf.co/unsloth/gemma-4-26B-A4B-it-GGUF:UD-IQ4_XS`, `gemma4:31b`, `gemma4:12b`
