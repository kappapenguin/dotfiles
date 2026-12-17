---
name: handoff
description: Save or resume state via root HANDOFF.md across threads, editors, or compaction. Don't use for project docs.
---

- At start (unless injected), check root `HANDOFF.md` `branch`/`HEAD` against git and live status of any listed remote `thread_id`/`task_id`; rebuild from workspace state first if missing or stale.
- Overwrite in place (no append log; exclude via `.git/info/exclude` without mutating tracked `.gitignore`; never stage/commit) within 150 lines and 6,000 chars, workspace-relative paths only, zero secrets/PII; keep `branch`, `HEAD`, base/audited SHA, active `thread_id`/`task_id`, status, dirty files, artifacts, and next commands at top.
