---
name: learn
description: Distill session corrections or explicit lessons into minimal, approval-gated rule/skill updates. Don't use for routine coding, README docs, or HANDOFF.md.
---

1. **Extract & filter**: use given arguments if provided; otherwise scan recent turns for corrections, failed-to-fixed root causes, and non-obvious constraints. Drop one-off workarounds, general knowledge, harness/tool quirks, and any secrets, PII, or machine-local paths. Stop if nothing durable remains.
2. **Place & tighten (SSOT)**: keep repo- or stack-specific rules in the workspace (`AGENTS.md`, `.agents/rules/*.md`, `.agents/skills/<id>/SKILL.md`); promote to shared `dotagents/.agents/{rules,skills}/` only when reusable across repos. Read target files first, merge into existing bullets, prune stale/duplicate lines, keep vendor/model-agnostic prose, and stay within file size/line limits.
3. **Propose first (mandatory)**: never edit before approval; present each target path, concise rationale, and exact diff (plus what was pruned or skipped, if relevant).
4. **Apply & verify on approval**: edit SSOT files only (never hand-edit generated outputs), re-run setup sync when shared config changed, and run repository validation/tests to confirm clean formatting and zero secret/path leaks.
