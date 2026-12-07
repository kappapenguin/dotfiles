# dotfiles

Cross-platform monorepo for personal environment configurations (`dotagents/`, `nvim/`) with single-file `setup.py` and unified `./setup` launchers.

- Public repository: zero machine-local paths, usernames, tokens, or secrets.
- Encoding & EOL: `.ps1` = UTF-8 with BOM (CRLF); `setup.cmd` = UTF-8 without BOM (CRLF); `setup`, `setup.py`, `.sh`, `.githooks/*`, `.md`, `.json`, `.jsonc`, `.yml`, `.yaml`, `.toml`, `.mjs`, `.lua`, `.gitignore`, `.gitattributes` = UTF-8 without BOM (LF).
- Executable bits: maintain Git mode `100755` on `setup`, `setup.py`, `dotagents/.agents/skills/delegate-opencode/scripts/delegate-opencode.sh`, `.githooks/post-merge`, and `.githooks/post-rewrite`.
- Validation: run `./setup --validate` (or `./setup --validate --skip-global`) on every change.
- Follow subdirectory guides in `dotagents/AGENTS.md` and `nvim/AGENTS.md`.
