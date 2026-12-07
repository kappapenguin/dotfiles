# dotfiles

Windows / Linux の好きな場所にクローンし、対話選択または 1 コマンド (`./setup`) でセットアップできるクロスプラットフォーム dotfiles リポジトリです。
設定の実体はクローン先に置いたままシンボリックリンク / ジャンクションで各環境へ接続するため、本体の編集がそのまま反映され、`git pull` で最新化と再同期も行えます。

## 構成

```text
dotfiles/
├─ setup                  # 統一エントリポイント (Linux/macOS/WSL/Git Bash; Windows PowerShell へも自動転送)
├─ setup.cmd              # Windows (PowerShell / cmd) から ./setup (.\setup) で呼ぶためのランチャー
├─ dotagents/             # AI エージェント共通ルール・スキル・フック・OpenCode 既定設定
├─ nvim/                  # LazyVim ベースの Neovim 設定
├─ scripts/
│  ├─ setup.ps1           # Windows 側セットアップ本体
│  └─ validate.ps1        # リポジトリ全体・エンコーディング・リンク状態の一括検証
└─ .githooks/             # git pull (merge / rebase) 後に選択済みモジュールを自動再同期
```

## 1 コマンドセットアップ

任意のディレクトリにクローンし、Windows / Linux 共通の `./setup` コマンドを実行します（cmd.exe のみ `.\setup`）。

```bash
git clone https://github.com/kappapenguin/dotfiles.git && cd dotfiles
./setup
```

> 初回適用時に既存のディレクトリや設定ファイルがある場合は削除せず、リンク対象は `*.bak.<timestamp>`、JSON/JSONC は `*.bak` に退避します。

## モジュール選択と統一コマンド

| モジュール | 配布先 (Windows) | 配布先 (Linux / macOS) |
| --- | --- | --- |
| `dotagents` | `~/.gemini/config/*.json`, `~/.agents/skills`, `~/.claude/skills`, `~/.config/opencode/opencode.jsonc` | `~/.gemini/config/*.json`, `~/.agents/skills`, `~/.claude/skills`, `${XDG_CONFIG_HOME:-~/.config}/opencode/opencode.jsonc` |
| `nvim` | `%LOCALAPPDATA%\nvim` (Junction) | `${XDG_CONFIG_HOME:-~/.config}/nvim` (Symlink) |

Windows (PowerShell / Git Bash) でも Linux / macOS でもオプションは完全に共通です。

```bash
./setup                         # 対話選択 (番号でトグル / a=全選択 / n=解除 / Enter=適用)
./setup --all                   # 全モジュール一括適用 (-a)
./setup nvim                    # 指定モジュールのみ適用 (複数可: ./setup dotagents nvim)
./setup --modules dotagents,nvim # カンマ区切り指定 (-m)
./setup --check                 # 変更なしの状態確認
./setup --update                # git pull --ff-only + 保存済みモジュールを再同期 (-u)
./setup --validate              # リポジトリ・エンコーディング・リンク状態を一括検証
./setup --validate --skip-global # リポジトリ内の静的チェックのみ
./setup --skip-claude           # ~/.claude/skills リンクを省略 (dotagents)
./setup --skip-hook             # git core.hooksPath の自動設定をスキップ
```

## 更新 (`git pull`) と自動反映

- **通常の編集**: `nvim/` や `dotagents/.agents/skills/` はリンク経由で直接参照されるため、リポジトリ内を編集すると即座に反映されます。
- **`git pull` での自動同期**: セットアップ適用時にローカル設定 `core.hooksPath = .githooks` が有効になり、`.dotfiles-state.json`（Git 管理外）に選択したモジュールが記録されます。以降の `git pull` 実行時は `post-merge` / `post-rewrite` フックが保存済みモジュールのみを自動で再同期します（新設ルールファイル等の反映）。
- **1 コマンドで pull + 同期**: `./setup --update`

## モジュールの追加方法

1. リポジトリ直下に新しいディレクトリ（例: `wezterm/`）を追加します。
2. `scripts/setup.ps1` の `$ModuleRegistry` と `Invoke-ModuleSync`、`setup` の `MODULE_NAMES` / `MODULE_DESCS` と `case "$mod"` にハンドラを追記します。
