---
name: handoff
description: Thread/editor handoff via root HANDOFF.md and T3 thread recovery. Don't use for README or API docs.
---

- **Resume**: if root `HANDOFF.md` is missing or its `branch`/`HEAD` mismatches git, in T3 Code recover from the latest project thread via `t3_thread_list` + `t3_thread_read` (or fork via `t3_thread_transfer`).
- **Write**: overwrite stale sections in root `HANDOFF.md` (no append-only log); record `branch`, `HEAD`, dirty files, workspace-relative artifact/image paths, and exact next commands (no machine-local paths).
