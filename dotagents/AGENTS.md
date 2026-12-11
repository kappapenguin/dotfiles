# dotagents

SSOT for shared agent rules, skills, and model slots under `.agents/`; never hand-edit generated global files or links.

- `.agents/rules/*.md` (`always_on`) and `.agents/skills/<id>/SKILL.md`: keep vendor-, model-, and harness-agnostic; `../setup.py` enforces line/byte budgets, negative skill triggers, and forbidden harness terms.
- `.agents/models.json`: default `mode_policy` and `worker` / `review` / `title` slots, optionally overridden per machine by `${XDG_CONFIG_HOME:-~/.config}/dotagents/models.local.json`.
- `.agents/opencode.defaults.json`: shared `formatter`, `tool_output`, and `commands` merged into global OpenCode config alongside generated mode instructions.
- Sync with `../setup dotagents` (`--check`, `--skip-claude`) and keep `README.md` / `../setup.py` aligned when adding or renaming rules or skills.
