---
name: handoff
description: Save or resume state via .handoff/session.md across threads, editors, or compaction. Don't use for project docs.
---

- At start (unless injected), check `.handoff/session.md` `branch`/`HEAD` against git and inspect `.handoff/task.md` if present; rebuild from workspace state first if missing or stale.
- Overwrite in place (no append log; exclude `.handoff/` via `.git/info/exclude` without mutating tracked `.gitignore`; never stage/commit) within 150 lines and 6,000 chars, workspace-relative paths only, zero secrets/PII; keep `branch`, `HEAD`, base/audited SHA, active review round/status, dirty files, deliverables (`docs/` / `.reports/`), and next commands at top.
