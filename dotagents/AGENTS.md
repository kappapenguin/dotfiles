# dotagents

- Edit only `.agents/` SSOT (never generated files/symlinks): vendor/harness-agnostic bare imperatives, no rationale/known facts/schemas.
- Keep `num_ctx` uniform across `orchestrator`/`worker`/`review` in `local-mode-models.template.json` to avoid single-GPU reloads; differentiate roles via `reasoning_effort`, `num_predict`, and `steps`.
- Sync `README.md` on rule/skill add/rename; from repo root run `./setup dotagents` and `./setup --validate`.
