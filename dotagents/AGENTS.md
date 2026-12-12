# dotagents

SSOT for shared agent rules, skills, model slots, and MCP servers under `.agents/`; never hand-edit generated global files or links.

- `.agents/rules/*.md` (`always_on`) and `.agents/skills/<id>/SKILL.md`: keep vendor-, model-, and harness-agnostic; `../setup.py` enforces line/byte budgets, negative skill triggers, and forbidden harness terms.
- `.agents/models.json`: default `mode_policy` and `worker` / `review` / `title` slots; the shared default configuration is the only source.
- `.agents/mcp.json`: default MCP servers with exactly one transport (`command` stdio or `url` remote) plus optional `enabled` / `requires_env`, resolved per machine and merged into each harness config.
- `.agents/opencode.defaults.json`: shared `formatter`, `tool_output`, and `commands` merged into global OpenCode config alongside generated mode instructions.
- Sync with `../setup dotagents` (`--check`, `--skip-claude`) and keep `README.md` / `../setup.py` aligned when adding or renaming rules or skills.
