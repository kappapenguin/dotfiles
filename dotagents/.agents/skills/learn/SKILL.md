---
name: learn
description: Reflect on session fixes or user-specified lessons and propose durable rule/skill updates before applying. Don't use for routine coding, README docs, or HANDOFF.md.
---

1. **Identify the lesson**: if focus/arguments are given, use them; otherwise scan recent turns for corrections, failed attempts vs. eventual fixes, and non-obvious constraints. If nothing reusable emerged, say so and stop without proposing edits.
2. **Classify & scope** (omit general knowledge, tool schemas, and harness prompts):
   - **Rule** (short guardrail/invariant): workspace `AGENTS.md` or `.agents/rules/*.md`; global rules go to `dotfiles/dotagents/.agents/rules/` (never hand-edit generated `~/.gemini/GEMINI.md` or `opencode.jsonc`).
   - **Skill** (reusable multi-step workflow): workspace `.agents/skills/<id>/SKILL.md`; global skills go to `dotfiles/dotagents/.agents/skills/<id>/SKILL.md`.
   - **Prefer updates over new files**: inspect existing rules/skills first, merge into them, and prune cross-file duplicates/stale text.
3. **Propose before writing (mandatory)**: never edit config files immediately. Present a concise proposal with:
   - Classification (Rule / Skill), Scope (Workspace / Global), Target path
   - Root cause / rationale
   - Exact diff or additions (matching existing frontmatter/trigger/size conventions)
4. **Apply only after explicit approval**: edit the approved target(s). For global `dotfiles/dotagents/` changes, also sync and validate (`./setup dotagents` + `./setup --validate --skip-global`).
