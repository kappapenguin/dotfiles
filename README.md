# dotfiles

Windows / Linux の好きな場所にクローンし、対話選択または 1 コマンドでセットアップできるクロスプラットフォーム dotfiles リポジトリです。
設定の実体はクローン先に置いたままシンボリックリンク / ジャンクションで各環境へ接続するため、本体の編集がそのまま反映され、`git pull` で最新化と再同期も行えます。

## 構成

```text
dotfiles/
├─ dotagents/             # AI エージェント共通ルール・スキル・フック・OpenCode 既定設定
├─ nvim/                  # LazyVim ベースの Neovim 設定
├─ setup.ps1              # Windows 用セットアップ / アップデートスクリプト
├─ setup.sh               # Linux / macOS 用セットアップ / アップデートスクリプト
├─ scripts/validate.ps1   # リポジトリ全体・エンコーディング・リンク状態の一括検証
└─ .githooks/             # git pull (merge / rebase) 後に選択済みモジュールを自動再同期
```

## 1 コマンドセットアップ

任意のディレクトリにクローンし、OS に応じたスクリプトを実行します。

### Windows (PowerShell)

```powershell
git clone https://github.com/kappapenguin/dotfiles.git; cd dotfiles
.\setup.ps1
```

### Linux / macOS (Bash)

```bash
git clone https://github.com/kappapenguin/dotfiles.git && cd dotfiles
./setup.sh
```

> 初回適用時に既存のディレクトリや設定ファイルがある場合は削除せず、リンク対象は `*.bak.<timestamp>`、JSON/JSONC は `*.bak` に退避します。

## モジュール選択と主なオプション

| モジュール | 配布先 (Windows) | 配布先 (Linux / macOS) |
| --- | --- | --- |
| `dotagents` | `~/.gemini/config/*.json`, `~/.agents/skills`, `~/.claude/skills`, `~/.config/opencode/opencode.jsonc` | `~/.gemini/config/*.json`, `~/.agents/skills`, `~/.claude/skills`, `${XDG_CONFIG_HOME:-~/.config}/opencode/opencode.jsonc` |
| `nvim` | `%LOCALAPPDATA%\nvim` (Junction) | `${XDG_CONFIG_HOME:-~/.config}/nvim` (Symlink) |

### よく使うオプション

- **対話選択**（番号でトグル、`a`=全選択、`n`=解除、Enter=適用）:
  - Windows: `.\setup.ps1` / Linux: `./setup.sh`
- **全モジュール一括適用**:
  - Windows: `.\setup.ps1 -All` / Linux: `./setup.sh --all`
- **特定モジュールのみ適用**:
  - Windows: `.\setup.ps1 -Modules nvim` / Linux: `./setup.sh --modules nvim`
- **変更なしの状態確認**:
  - Windows: `.\setup.ps1 -CheckOnly` / Linux: `./setup.sh --check`
- **Claude スキルリンクを省略**:
  - `-SkipClaude` / `--skip-claude`

## 更新 (`git pull`) と自動反映

- **通常の編集**: `nvim/` や `dotagents/.agents/skills/` はリンク経由で直接参照されるため、リポジトリ内を編集すると即座に反映されます。
- **`git pull` での自動同期**: セットアップ適用時にローカル設定 `core.hooksPath = .githooks` が有効になり、`.dotfiles-state.json`（Git 管理外）に選択したモジュールが記録されます。以降の `git pull` 実行時は `post-merge` / `post-rewrite` フックが保存済みモジュールのみを自動で再同期します（新設ルールファイル等の反映）。
- **1 コマンドで pull + 同期**:
  - Windows: `.\setup.ps1 -Update`
  - Linux: `./setup.sh --update`

## 検証

```powershell
.\scripts\validate.ps1                  # 全体・エンコーディング・Git 権限・環境リンクをチェック
.\scripts\validate.ps1 -SkipGlobalCheck # リポジトリ内の静的チェックのみ
```

## モジュールの追加方法

1. リポジトリ直下に新しいディレクトリ（例: `wezterm/`）を追加します。
2. `setup.ps1` の `$ModuleRegistry` と `Invoke-ModuleSync`、`setup.sh` の `MODULE_NAMES` / `MODULE_DESCS` と `case "$mod"` にハンドラを追記します。
