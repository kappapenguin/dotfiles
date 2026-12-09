# dotfiles

Windows / Linux の好きな場所にクローンし、対話選択または 1 コマンド (`./setup`) でセットアップできるクロスプラットフォーム dotfiles リポジトリです。
本体ロジックは単一ファイル [setup.py](setup.py)（Python 3.8+ 標準ライブラリのみ）に集約し、`setup` / `setup.cmd` は薄いランチャーとして動作します。リンク接続によりクローン先の編集が即座に反映され、`git pull` で自動更新も行えます。

## 構成

```text
dotfiles/
├─ setup.py     # 統一セットアップ / 同期 / 更新 / 検証本体 (単一ファイル)
├─ setup        # POSIX (Linux/macOS/WSL/Git Bash) 用ランチャー
├─ setup.cmd    # Windows (PowerShell/cmd) から ./setup (.\setup) で呼ぶランチャー
├─ dotagents/   # AI エージェント共通ルール・スキル・フック・OpenCode 既定設定
├─ nvim/        # LazyVim ベースの Neovim 設定
├─ tests/       # setup.py 単体・E2E テスト
├─ .githooks/   # 自動検証 (pre-commit / pre-push) と pull 後自動再同期
└─ .github/     # クロスプラットフォーム CI ワークフロー
```

## 前提条件と 1 コマンドセットアップ

- **Python 3.8+** が必要です（未導入の Windows では `winget install -e --id Python.Python.3.13`）。
- **Node.js** が必要です（`dotagents` の SessionStart フック `session-start.mjs` 用）。
- **Neovim 0.11.2+** が必要です（`nvim` モジュール）。外部 CLI フォーマッタ・リンタは言語ごとの任意依存です。

```bash
git clone https://github.com/kappapenguin/dotfiles.git && cd dotfiles
./setup   # Windows cmd.exe のみ .\setup
```

既存の設定ディレクトリ（`nvim`・`~/.agents/skills`・`~/.claude/skills`）は `*.bak.<timestamp>` に退避したうえでリンクに置き換え、既存の JSON/JSONC も `*.bak.<timestamp>` に退避します。管理キーの扱いなど詳細は [dotagents/README.md](dotagents/README.md) と [nvim/README.md](nvim/README.md) を参照してください。

## モジュール選択と統一コマンド

| モジュール | 配布先 (Windows) | 配布先 (Linux / macOS) | 詳細 |
| --- | --- | --- | --- |
| `dotagents` | `~/.gemini/GEMINI.md`, `~/.gemini/config/*.json`, `~/.agents/skills`, `~/.claude/skills`, `${XDG_CONFIG_HOME:-~/.config}/opencode/opencode.jsonc` | 左記同 | [dotagents/README.md](dotagents/README.md) |
| `nvim` | `${XDG_CONFIG_HOME:-%LOCALAPPDATA%}/nvim` (Junction) | `${XDG_CONFIG_HOME:-~/.config}/nvim` (Symlink) | [nvim/README.md](nvim/README.md) |

```bash
./setup                          # 対話選択 (番号トグル / a=全選択 / n=解除 / Enter=適用)
./setup --all                    # 全モジュール一括適用 (-a)
./setup nvim                     # 指定モジュールのみ適用 (複数可: ./setup dotagents nvim)
./setup --modules dotagents,nvim # カンマ区切り指定 (-m)
./setup --profile <name>         # dotagents モデルプロファイル切替 (default / worker-max / local-max / worker-local / auto)
./setup --check                  # 変更なしの状態確認 (未反映・エラー時は非0終了)
./setup --update                 # git pull --ff-only + 保存済みモジュールを再同期 (-u)
./setup --validate               # 静的・環境リンクの一括検証 (--skip-global でローカルのみ)
./setup --test                   # 単体テストの実行 (tests/)
./setup --skip-claude            # ~/.claude/skills リンクを省略 (--no-skip-claude で解除)
./setup --skip-hook              # git core.hooksPath の設定をスキップ (設定済みの .githooks も解除)
./setup --allow-worktree         # リンクされた git worktree からのセットアップを許可
```

指定モジュールのみの適用は保存済みの選択へマージされ、`--all` または対話選択では全選択がそのまま保存されます。

## 更新とモジュールの追加

- **編集の即時反映 / 自動同期 / フック検証**: リンク先はクローン先を直接参照します。セットアップ時に `core.hooksPath = .githooks` と `.dotfiles-state.json` が設定されるため、`git pull`（または `./setup --update`）では `post-merge` が保存済みモジュールを自動再同期し、コミット時の `pre-commit` は `--validate --skip-global`、プッシュ時の `pre-push` は `--test` を実行します（`DOTFILES_SKIP_HOOK=1` で一時スキップ可）。
- **モジュールの追加**: 直下にディレクトリを追加し、`<name>/README.md` と `<name>/AGENTS.md` を作成したうえで、`setup.py` の `MODULES` へ `make_dir_link_module(...)` を 1 行追加します。配布先の解決には `link_resolver`（例: `lambda home: home / ".config" / name`）を定義します。`.sh` / `.githooks/*` の Git 実行モード `100755` は検証で自動チェックされます。
