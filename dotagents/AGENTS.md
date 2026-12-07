# dotagents

Single source of truth for shared agent customizations under `.agents/`; never hand-edit generated global configs (`~/.gemini/GEMINI.md`, `~/.gemini/config/{skills,rules,hooks}.json`, `opencode.jsonc`, links).

- `rules/common/`: all agents (no delegation/commander policy). `rules/commander/`: Orchestrator-only (never in OpenCode `instructions`).
- Commander-only skills in `.agents/skills/`: add a `skill.use` `deny` policy in `.agents/opencode.defaults.json` so OpenCode workers hide them.
- Structural changes in `.agents/` (add/remove/rename skills, rules, hooks, defaults): update `README.md` (and `../setup.py` if wiring changes) in the same change.
- Zero machine-local paths or usernames (`~`, `<REPO>`, relative paths).
- Run `../setup --validate` on every change and `../setup dotagents` to sync (`--check`, `--skip-claude`).
