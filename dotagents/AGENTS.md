# dotagents

Single source of truth for shared agent customizations under `.agents/`; never hand-edit generated global configs (`~/.gemini/GEMINI.md`, `~/.gemini/config/{skills,rules,hooks}.json`, `opencode.jsonc`, links).

- `models.json`: SSOT for composable model profiles (`default`, `worker-max`, `local-max`, `auto`; supports `extends`, `audit`, `runtime`, `verify`), overridden by `${XDG_CONFIG_HOME:-~/.config}/dotagents/models.local.json` (`../setup --profile <name>`) and `<workspace>/.agents/models[.local].json`. Never hardcode model IDs elsewhere.
- `rules/common/`: all agents (no delegation/commander policy); OpenCode loads `always_on` rules from non-`commander` dirs in `rules.json`. `rules/commander/`: Orchestrator-only, distributed only to Antigravity's `GEMINI.md` (never in OpenCode `instructions`, to prevent worker recursion).
- Commander-only skills in `.agents/skills/`: add a `skill.use` `deny` policy in `.agents/opencode.defaults.json` so OpenCode workers hide them.
- Structural changes in `.agents/` (add/remove/rename skills, rules, hooks, models, defaults): update `README.md` (and `../setup.py` if wiring changes) in the same change.
- Apply local edits to the environment with `../setup dotagents` (`--check`, `--skip-claude`).
