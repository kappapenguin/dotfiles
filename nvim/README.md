# nvim

LazyVim（Neovim 0.11.2+）ベースの個人用 Neovim 設定です。リポジトリルートの `./setup nvim` でリンクを配布します。

## 構成

```text
nvim/
├─ init.lua            # オプション・FileType 別インデント・キーマップ・CharCount
├─ lazyvim.json        # LazyVim extras (Biome・Rust・Tailwind など) の有効化
├─ lua/config/lazy.lua # lazy.nvim / LazyVim ブートストラップ
├─ lua/plugins/        # blink.cmp / colorscheme / formatting / lsp / markdown / treesitter
├─ snippets/           # markdown・html 用カスタムスニペット
├─ .markdownlint.json  # markdownlint-cli2 用設定 (MD013/MD033/MD041 無効化)
└─ stylua.toml         # Lua フォーマット規約 (2 spaces / width 120)
```

## 使い方

```bash
# リポジトリルート (dotfiles/) から実行
./setup nvim
./setup --validate
stylua --check --config-path nvim/stylua.toml nvim
```

## 主なカスタマイズ

- **基本動作 (`init.lua`)**: 既定 2 スペースインデント（`gdscript` / `make` / `go` / `gitconfig` はタブ）、自動折り返し・スペルチェック無効化、`jj` エスケープ・ビジュアルスクロール・`:CharCount`。
- **プラグイン (`lua/plugins/`)**: `tokyonight`（不要警告色の上書き）、`blink.cmp`（`<C-n>`/`<C-p>`/`<Tab>`/`<S-Tab>`/`<C-space>`/`<C-e>`）、`conform.nvim` + `lsp`（Godot `gdscript`、Rust + Dioxus + Tailwind）、`nvim-lint`（`markdownlint-cli2`、`render-markdown.nvim` 無効化）。Biome は `lazyvim.json` の extra (`lazyvim.plugins.extras.lang.typescript.biome`) で有効化しています。

## 外部 CLI ツール

設定から呼び出すツールは任意依存で、未導入なら該当機能のみ無効になります。

| ツール | 用途 |
| --- | --- |
| `markdownlint-cli2` | Markdown の lint・format（`lua/plugins/markdown.lua`、設定は `.markdownlint.json`） |
| `gdformat` | Godot `gdscript` のフォーマット |
| `dx` / `rustywind` | Dioxus（`dx`）と Tailwind クラス整列（`rustywind`） |
| `stylua` | このリポジトリの Lua 設定自体のフォーマット（`stylua.toml`） |
