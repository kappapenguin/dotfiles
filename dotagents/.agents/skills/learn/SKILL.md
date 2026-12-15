---
name: learn
description: Distill non-obvious session corrections into minimal, approval-gated SSOT rule/skill diffs. Don't use for routine coding, README docs, or HANDOFF.md.
---

1. **Filter (Default NOOP)**: check explicit args first, else user overrides, multi-attempt `failed -> fixed` causes, and recurring cross-round audit defects/bottlenecks.
   - **Hard-drop**: model-known tech/practice facts; code/schema/doc-readable facts; test/linter/hook-enforced constraints; one-off fixes, env glitches, local paths, secrets/PII.
   - **Counterfactual gate**: keep only what a fresh agent reading the repo and config would still repeat (cap 1-3 items; if empty, reply in one line and stop).
2. **Route**: read targets first; edit/delete stale or overlapping lines before adding, preferring code/validator enforcement or on-demand `SKILL.md` / repo `AGENTS.md` over global `always_on` rules and verifying line/byte caps. Multi-step procedures -> `[dotagents/].agents/skills/<id>/SKILL.md` (with `Don't use for...`); 1-line invariants -> `AGENTS.md` (repo-specific) or `dotagents/.agents/rules/*.md` (cross-repo). Never edit generated global files.
3. **Gate**: before writing or syncing (unless user explicitly asked to apply), output numbered items (`#1`, ...) with ONLY `Target` (SSOT path, scope, line delta), `Why` (1-line trigger -> invariant), and `Diff` (unified diff).
4. **Apply**: for `dotagents/` edits, sync `dotagents/README.md` on added/renamed/rescoped items, run `<dotfiles-root>/setup dotagents`, and pass `<dotfiles-root>/setup --validate` plus workspace tests.
