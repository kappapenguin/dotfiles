# agentcontrol

Single source of truth for shared agent rules and skills; `.agents/` is the only edit target.

- Edit only `.agents/`; never hand-edit generated global configs (`~/.gemini/config/{skills,rules,hooks}.json`, `opencode.jsonc`, junctions).
- `rules/common/`: all agents (no delegation/commander policy). `rules/commander/`: Orchestrator-only (never in OpenCode `instructions`).
- Zero machine-local paths or usernames (`~`, `<REPO>`, relative paths).
- Validate every change with `.\scripts\validate.ps1`. Re-run `.\scripts\sync.ps1` (`-CheckOnly`, `-SkipClaude`) when adding `rules/common/*.md`, changing `opencode.defaults.json` or `hooks/`, or setting up a machine.
