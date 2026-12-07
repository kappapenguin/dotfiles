---
name: project-bootstrap
description: Bootstraps a lean project-specific AGENTS.md assuming global workflow rules already exist. Don't use to edit global skills in agentcontrol (use skill-author instead).
---

# Project Bootstrap

- Delegate a read-only repo probe (`role: "research"`, `opencode-go/deepseek-v4.1-flash`) to collect build/test/lint commands and non-obvious constraints.
- Draft a minimal root `AGENTS.md` with ONLY what Neon doesn't already know and global rules don't cover: exact commands, non-obvious architecture/hardware limits, stricter local delegation overrides.
- Delegate writing `AGENTS.md` to OpenCode Flash.
