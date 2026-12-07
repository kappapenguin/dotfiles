# agentcontrol

Single source of truth for shared agent customizations under `.agents/`; never hand-edit generated global configs (`~/.gemini/config/{skills,rules,hooks}.json`, `opencode.jsonc`, junctions).

- `rules/common/`: all agents (no delegation/commander policy). `rules/commander/`: Orchestrator-only (never in OpenCode `instructions`).
- Commander-only skills in `.agents/skills/`: add a `skill.use` `deny` policy in `.agents/opencode.defaults.json` so OpenCode workers hide them.
- Structural changes in `.agents/` (add/remove/rename skills, rules, hooks, defaults): update `README.md` (and `scripts/{sync,validate}.ps1` if wiring changes) in the same change.
- Zero machine-local paths or usernames (`~`, `<REPO>`, relative paths).
- Run `.\scripts\validate.ps1` on every change. Re-run `.\scripts\sync.ps1` (`-CheckOnly`, `-SkipClaude`) when adding/removing/renaming `rules/common/*.md` or `hooks/*`, editing `opencode.defaults.json`, or setting up a machine.
