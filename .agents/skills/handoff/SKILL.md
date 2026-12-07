---
name: handoff
description: Reads/updates root HANDOFF.md and recovers prior thread context across threads or editors. Don't use for README or API docs.
---

# Handoff

- **Resume / new thread**: read root `HANDOFF.md` and check `branch`/`HEAD` against `git status --short; git log -1 --oneline`. In T3 Code, if `HANDOFF.md` is missing or stale, recover context via `t3_thread_list` + `t3_thread_read` (or fork via `t3_thread_transfer`).
- **Write / before switching threads**: overwrite stale sections in root `HANDOFF.md` with `branch`/`HEAD`/dirty files, verified facts (commands/results), key decisions, blockers, workspace-relative artifact/image paths, and exact runnable next commands.
- **Execution**: delegate writing `HANDOFF.md` to OpenCode Flash; never include secrets or machine-specific paths.
