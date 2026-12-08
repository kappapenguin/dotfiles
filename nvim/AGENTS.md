# AGENTS.md — nvim

LazyVim-based Neovim Lua configuration (`init.lua`, `lua/`, `snippets/`, `.markdownlint.json`).

- Format Lua files with `stylua` following `stylua.toml` (enforced by CI and `./setup --validate` when installed).
- Do not hand-edit `lazy-lock.json` or `lazyvim.json` unless intentionally updating plugins.
- Structural changes under `nvim/`: update `README.md` in the same change.
