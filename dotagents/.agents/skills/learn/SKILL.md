---
name: learn
description: Capture session corrections or user-specified lessons as proposed rule/skill updates before applying. Don't use for routine coding, README docs, or HANDOFF.md.
---

1. **Extract**: use given focus/arguments if provided; otherwise inspect recent turns for corrections, failed-to-fixed root causes, and non-obvious constraints. Stop without changes if nothing durable emerged.
2. **Target (SSOT)**: workspace -> `AGENTS.md`, `.agents/rules/*.md`, or `.agents/skills/<id>/SKILL.md`; shared -> `dotagents/.agents/{rules,skills}/`. Edit the SSOT, then re-run setup to sync and validate; never hand-edit generated outputs. Follow `env-and-safety.md` minimalism and vendor-agnostic rules.
3. **Propose first (mandatory)**: never write before approval; present target path, rationale, and exact diff.
4. **Apply on approval**: edit approved target(s), then sync and validate.
