---
name: skill-author
description: Adds, updates, and validates cross-editor rules and skills in agentcontrol/.agents/. Don't use for project AGENTS.md (use project-bootstrap).
---

# Skill & Rule Authoring

- **Minimalism**: pass the Neon knowledge test - keep only personal policies, exact IDs/commands/paths, and non-obvious constraints; trim bloat on every update.
- **Recursion guard**: `rules/common/` loads into OpenCode workers, so never put delegation/commander rules there; commander rules live only in `rules/commander/`.
- **Naming**: kebab-case `name` == folder name; include a negative trigger in `description`.
- **Validate & sync**: run `.\scripts\validate.ps1`; re-run `.\scripts\sync.ps1` only for a new `rules/common/*.md` or a fresh machine.
