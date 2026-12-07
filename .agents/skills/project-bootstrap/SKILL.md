---
name: project-bootstrap
description: Generates a minimal project AGENTS.md assuming global rules exist. Don't use to edit agentcontrol (use skill-author).
---

# Project Bootstrap

- Delegate a read-only repo probe (`role: "research"`, `opencode-go/deepseek-v4.1-flash`) to collect build/test/lint commands and non-obvious constraints.
- Draft a minimal root `AGENTS.md` with ONLY what Neon doesn't already know and global rules don't cover: exact commands, non-obvious architecture/hardware limits, stricter local delegation overrides.
- Delegate writing `AGENTS.md` to OpenCode Flash.
