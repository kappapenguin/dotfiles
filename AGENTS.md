# dotfiles

Cross-platform monorepo (`dotagents/`, `nvim/`) managed by single-file `setup.py` and unified `./setup` launchers.

- **Artifact principles**: merge into existing files/helpers before adding new ones; prune dead code, unused imports, cross-file duplicates, and stale docs on every edit.
- **SSOT**: `MODULES` in `setup.py` defines modules; `dotagents/.agents/` defines agent config; `nvim/` defines Neovim config. Keep `README.md` / `AGENTS.md` in sync.
- **Public repo**: zero machine-local paths, usernames, tokens, or secrets.
- **Encoding & EOL**: `.ps1` = UTF-8 with BOM (CRLF); `setup.cmd` = UTF-8 without BOM (CRLF); `setup`, `setup.py`, `.sh`, `.githooks/*`, `.md`, `.json`, `.jsonc`, `.yml`, `.yaml`, `.toml`, `.mjs`, `.lua`, `.gitignore`, `.gitattributes` = UTF-8 without BOM (LF).
- **Executable bits**: keep Git mode `100755` on `setup`, `setup.py`, `.githooks/*`, and `*.sh`.
- **Quality gates**: pass `./setup --validate` (or `./setup --validate --skip-global`) and `./setup --test` on every change; `.githooks/pre-commit` runs `--validate --skip-global` and `.githooks/pre-push` runs `--test` (`DOTFILES_SKIP_HOOK=1` to bypass).
- **Subdirectories**: follow `dotagents/AGENTS.md` and `nvim/AGENTS.md`.
