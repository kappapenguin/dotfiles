---
name: learn
description: Distill lessons into gated rule/skill diffs. Don't use for code, docs, or HANDOFF.md.
---

1. **Filter (Default NOOP)**: check explicit args, else user overrides, multi-attempt `failed -> fixed` causes, and recurring audit defects/bottlenecks. Drop model-known facts, tool schemas, harness prompts, code/doc-readable or test/linter/hook-enforced rules, one-offs, env glitches, local paths, and secrets/PII. Keep only mistakes a fresh agent reading repo + config would repeat (1-3 items; if 0, reply in one line and stop).
2. **Route**: read targets first; merge/prune overlaps as vendor/model/harness-agnostic bare imperatives without rationale, within line/byte caps. Prefer code/validator checks or `SKILL.md` / repo `AGENTS.md` over `always_on` rules: procedures -> `[dotagents/].agents/skills/<id>/SKILL.md` (with `Don't use for...`); 1-line invariants -> repo `AGENTS.md` or `dotagents/.agents/rules/*.md`. Never edit generated files.
3. **Gate**: unless asked to apply, output `#1`..`#N` with ONLY `Target` (SSOT path, scope, line delta), `Why` (1-line trigger -> invariant), and `Diff` (unified diff) before writing.
4. **Apply**: for `dotagents/`, sync `dotagents/README.md` (and `setup.py` on add/rename), run `<dotfiles-root>/setup dotagents`, and pass `<dotfiles-root>/setup --validate` plus workspace tests.
