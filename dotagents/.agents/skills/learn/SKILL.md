---
name: learn
description: Distill non-obvious session corrections into minimal, approval-gated SSOT rule/skill diffs. Don't use for routine coding, README docs, or HANDOFF.md.
---

1. **Filter (Default NOOP)**: check explicit arguments first, else user overrides and multi-attempt `failed -> fixed` causes.
   - **Hard-drop**: model-known facts (language/stdlib/framework/CLI behavior, standard coding/git/test/security practices); facts readable from code, types, schemas, or docs; constraints caught--or cheaper to enforce--in tests, linters, hooks, or validators; one-off fixes, env glitches, tool schemas, vendor/model/harness quirks, local paths, and secrets/PII.
   - **Counterfactual gate**: keep **only** what a fresh agent reading the repo and config would still repeat. Cap at 1-3 items; if empty, reply in one line and stop.
2. **Route (SSOT & Token Cost)**: read targets first; edit or delete stale/overlapping lines before adding text.
   - **Placement**: multi-step procedures -> on-demand `.agents/skills/<id>/SKILL.md` (with `Don't use for...`); 1-line cross-cutting invariants -> `AGENTS.md` or `always_on` `.agents/rules/*.md`.
   - **Scope**: repo-specific -> workspace (`AGENTS.md`, `.agents/{rules,skills}/`); cross-repo -> `dotagents/.agents/{rules,skills}/` via `~/.agents/skills` target. Never edit generated global files or `models.json / mcp.json` (unless asked).
3. **Draft (Zero Bloat)**: write bare imperatives (`Do X` / `Never Y`)--no backstory, `"because..."` rationale, or filler in config files. Merge into existing bullets, prune duplicates within line/byte caps, and keep prose vendor/model/harness-agnostic.
4. **Gate**: never write or sync before approval. Output numbered items (`#1`, ...) with ONLY `Target` (SSOT path, scope, line delta), `Why` (1-line trigger -> invariant), and `Diff` (unified diff); no session recap. Wait for explicit approval.
5. **Apply**: write approved SSOT files as UTF-8 without BOM (LF). For shared `dotagents/` edits, sync `dotagents/README.md` on added/renamed items, run `<dotfiles-root>/setup dotagents`, and pass `<dotfiles-root>/setup --validate` (or `--skip-global`) plus workspace tests.
