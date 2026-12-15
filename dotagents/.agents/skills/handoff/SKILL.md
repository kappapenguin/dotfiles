---
name: handoff
description: Thread/editor handoff via root HANDOFF.md. Don't use for README or API docs.
---

- **Sync**: at start (unless injected), verify root `HANDOFF.md` `branch`/`HEAD` against git and check live status for any listed remote thread/task; if missing or stale, rebuild from workspace state before editing.
- **Format**: overwrite in place (no append log; never stage or commit) within 150 lines and 6,000 chars, using workspace-relative paths only and zero secrets/PII. Keep `branch`, `HEAD`, wave/audited base SHA and active remote `thread_id`/`task_id` (if any), status, dirty files, artifacts, and next commands at top.
