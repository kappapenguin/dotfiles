# agentcontrol - repository maintenance

Single source of truth for shared rules and skills. Edit only `.agents/`; never hand-edit generated global configs (`~/.gemini/config/*.json`, `opencode.jsonc`, junctions).

## Minimalism

Never write general knowledge Neon already knows. Record only personal policies, exact IDs/commands, and non-obvious constraints.

## Rule boundary

- `rules/common/`: every agent, including OpenCode workers — no delegation or commander policy.
- `rules/commander/`: Orchestrator-only; never added to OpenCode `instructions`.

## Commands

`.\scripts\validate.ps1`; `.\scripts\sync.ps1` (`-CheckOnly` dry report, `-SkipClaude` no Claude junction).

## Encoding and portability

- `.ps1` = UTF-8 **with** BOM (PS 5.1: no `&&`/`||`, use `;` and `$LASTEXITCODE`); `.md`/`.json`/`.jsonc`/`.gitignore` = UTF-8 **without** BOM.
- Zero machine-local paths or usernames; use `~`, `<REPO>`, or relative paths.
