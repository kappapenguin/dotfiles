# nvim

LazyVim（Neovim 0.10+）ベースの個人用 Neovim 設定です。リポジトリルートの `./setup nvim` でリンクを配布します。

## 構成

```text
nvim/
├─ init.lua            # オプション・FileType 別インデント・キーマップ・CharCount
├─ lua/config/lazy.lua # lazy.nvim / LazyVim ブートストラップ
├─ lua/plugins/        # blink.cmp / colorscheme / conform / lsp / markdown / treesitter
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
- **プラグイン (`lua/plugins/`)**: `tokyonight`（不要警告色の上書き）、`blink.cmp`（`<C-n>`/`<C-p>`/`<Tab>`）、`conform.nvim` + `lsp`（Godot `gdscript`、Rust + Dioxus + Tailwind、Biome）、`nvim-lint`（`markdownlint-cli2`、`render-markdown.nvim` 無効化）。
