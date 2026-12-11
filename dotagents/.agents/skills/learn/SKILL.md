---
name: learn
description: Capture session corrections or explicit lessons as minimal, approval-gated rule/skill updates. Don't use for routine coding, README docs, or HANDOFF.md.
---

1. **Extract**: use given arguments or scan recent turns for non-obvious, durable constraints; drop one-off fixes, general/model-known facts, harness quirks, and secrets/PII. Stop if nothing remains.
2. **Target (SSOT)**: repo/stack-specific -> workspace (`AGENTS.md`, `.agents/rules/*.md`, `.agents/skills/<id>/SKILL.md`); cross-repo -> `dotagents/.agents/{rules,skills}/`. Merge into existing items and prune stale/duplicate text.
3. **Propose first (mandatory)**: never write before approval; show target path, rationale, and exact diff.
4. **Apply on approval**: edit SSOT only (never generated outputs), sync shared config, and run repo validation/tests.
