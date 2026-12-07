# agentcontrol

Single source of truth for shared agent rules and skills; `.agents/` is the only edit target.

## Rules

- Edit only `.agents/`; never hand-edit generated global configs (`~/.gemini/config/{skills,rules,hooks}.json`, `opencode.jsonc`, junctions).
- `rules/common/`: all agents, no delegation/commander policy. `rules/commander/`: Orchestrator-only, never in OpenCode `instructions`.
- Zero machine-local paths or usernames; use `~`, `<REPO>`, or relative paths.

## Commands

`.\scripts\validate.ps1`; `.\scripts\sync.ps1` (`-CheckOnly` dry report, `-SkipClaude` no Claude junction).
