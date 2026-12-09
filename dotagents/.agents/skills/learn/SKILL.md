---
name: learn
description: Capture session corrections or user-specified lessons as proposed rule/skill updates before applying. Don't use for routine coding, README docs, or HANDOFF.md.
---

1. **Extract**: use given focus/arguments if provided; otherwise inspect recent turns for corrections, failed-to-fixed root causes, and non-obvious constraints. Stop without changes if nothing durable emerged.
2. **Target (SSOT)**: workspace -> `AGENTS.md`, `.agents/rules/*.md`, or `.agents/skills/<id>/SKILL.md`; global -> `dotfiles/dotagents/.agents/{rules,skills}/` (never hand-edit generated `~/.gemini/GEMINI.md` or `opencode.jsonc`). Follow `env-and-safety.md` minimalism & vendor-agnostic rules.
3. **Propose first (mandatory)**: never write before approval; present target path, rationale, and exact diff.
4. **Apply on approval**: edit approved target(s); for global `dotfiles/dotagents/` edits, run `./setup dotagents` and `./setup --validate --skip-global`.
