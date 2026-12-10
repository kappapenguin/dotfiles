---
name: handoff
description: Thread/editor handoff via root HANDOFF.md. Don't use for README or API docs.
---

- **Resume**: read root `HANDOFF.md` at start unless already injected. If it is missing or its `branch`/`HEAD` mismatches git, rebuild it from the current workspace state before editing code.
- **Write**: overwrite stale sections (no append-only log). Keep `branch`, `HEAD`, current status, dirty files, workspace-relative artifact/image paths, and exact next commands at the top; compact older milestones.
- **Budget**: stay within 150 lines and 6,000 characters, and never write machine-local paths.
