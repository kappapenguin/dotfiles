---
name: skill-author
description: Creates, updates, and validates cross-editor skills and rules inside agentcontrol/.agents/. Don't use for project-specific AGENTS.md scaffolding (use project-bootstrap instead).
---

# Skill & Rule Authoring

- **Minimalism (mandatory)**: never write knowledge Neon already knows (generic coding practices, textbook checklists, boilerplate templates). Keep only personal policies, exact IDs/commands/paths, and non-obvious constraints. Trim bloat on every update.
- **Recursion guard**: `rules/common/` loads into OpenCode workers -> never put delegation/commander rules there; commander rules live only in `rules/commander/`.
- **Naming**: kebab-case `name` == folder name; include a negative trigger in `description`.
- **Validate & sync**: run `.\scripts\validate.ps1` after every change. Re-run `.\scripts\sync.ps1` only when adding a new `rules/common/*.md` or setting up a new machine (existing rule edits and new skills reflect immediately).
