---
name: handoff
description: Reads, creates, or updates HANDOFF.md for handoff across sessions, devices, and editors without leaking secrets. Don't use for general API documentation or README writing.
---

# Handoff

- Read root `HANDOFF.md` at session start if present; overwrite stale sections rather than appending.
- Include verified facts (commands/results), key decisions, active blockers, and runnable next commands.
- Delegate writing `HANDOFF.md` to OpenCode Flash; never include secrets or machine-specific paths.
