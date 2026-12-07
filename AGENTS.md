# dotfiles

Cross-platform monorepo for personal environment configurations (`dotagents/`, `nvim/`).

- Public repository: zero machine-local paths, usernames, tokens, or secrets.
- Encoding & EOL: `.ps1` = UTF-8 with BOM (CRLF); `.sh`, `.githooks/*`, `.md`, `.json`, `.jsonc`, `.mjs`, `.lua`, `.gitignore`, `.gitattributes` = UTF-8 without BOM (LF).
- Executable bits: maintain Git mode `100755` on `setup.sh`, `dotagents/scripts/sync.sh`, `.githooks/post-merge`, and `.githooks/post-rewrite`.
- Validation: run `.\scripts\validate.ps1` (or `-SkipGlobalCheck`) on every change.
- Follow subdirectory guides in `dotagents/AGENTS.md` and `nvim/AGENTS.md`.
