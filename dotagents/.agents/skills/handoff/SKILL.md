---
name: handoff
description: Save or resume state via .handoff/session.md across threads, editors, or compaction. Don't use for project docs.
---

- On start (unless injected), compare `.handoff/session.md` `branch`/`HEAD` with git and check `.handoff/task.md` if present; rebuild if missing or stale.
- Overwrite in place (no append log), `<=150`L and `<=6,000` chars, workspace-relative paths only, zero secrets/PII. Keep at top: `branch`, `HEAD`, base/audited SHA, review round/status, dirty files, deliverables (`docs/` / `.reports/`), and next commands.
