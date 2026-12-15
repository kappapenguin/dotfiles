# dotfiles

Cross-platform monorepo (`dotagents/`, `nvim/`) managed by `setup.py` facade + `dotsetup/` package (Python 3.12+ stdlib only) and `./setup` launchers.

- **SSOT**: `MODULES` in `dotsetup/registry.py` registers modules (facade re-exports all symbols in `setup.py` `__all__`); `dotagents/.agents/` owns agent config; `nvim/` owns Neovim config. Keep `README.md` and `AGENTS.md` in sync with structural changes.
- **Hygiene**: merge into existing files/helpers; prune dead code, unused imports/private helpers, duplicates, and stale docs; zero machine-local paths or secrets.
- **Formats & modes**: follow `.gitattributes` (`setup.cmd` = CRLF no BOM; `.ps1` = CRLF with BOM; all other tracked text = LF no BOM) and keep Git mode `100755` on `setup`, `setup.py`, `.githooks/*`, and `*.sh`.
- **Verification**: pass `./setup --validate` (or `./setup --validate --skip-global`) and `./setup --test` (`DOTFILES_SKIP_HOOK=1` bypasses `.githooks/*`).
