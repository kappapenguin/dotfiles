---
name: handoff
description: Thread/editor handoff via root HANDOFF.md. Don't use for README or API docs.
---

- **Sync**: at start (unless injected), verify root `HANDOFF.md` `branch`/`HEAD` against git; if missing or stale, rebuild from workspace state before editing.
- **Format**: overwrite in place (no append log) within 150 lines and 6,000 chars, using workspace-relative paths only. Keep `branch`, `HEAD`, status, dirty files, artifacts, and next commands at top.
