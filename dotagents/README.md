# dotagents

エージェント用ルール・スキル・MCP サーバーの **Single Source of Truth**。`.agents/` を編集し、リポジトリルートの `./setup dotagents` で各環境へ配布します。

## 構成

```text
dotagents/
├─ .agents/
│  ├─ rules/*.md              # 汎用 always_on ルール (manifest なしで全走査)
│  ├─ skills/<id>/SKILL.md    # 汎用スキル
│  ├─ models.json             # 既定モデルスロット / 方針 (既定のみ)
│  ├─ mcp.json                # 既定 MCP サーバー (stdio / remote)
│  └─ opencode.defaults.json  # formatter · tool_output · commands
├─ AGENTS.md · README.md
```

## 使い方

```bash
# リポジトリルート (dotfiles/) から実行
./setup dotagents      # 配布 (既存ファイルは *.bak.<timestamp> に退避)
./setup --validate     # 全チェック
```

## 配布先

| 対象 | 内容 |
| --- | --- |
| 共通 | `~/.agents/skills` に `<REPO>/dotagents/.agents/skills` へのリンクを作成 |
| Claude | `~/.claude/skills` にリンクを作成 (`--skip-claude` で省略) |
| Gemini | `~/.gemini/` が存在する場合、`GEMINI.md` のマーカー区間へ `always_on` ルールと生成モードを同期し、`settings.json` の `mcpServers` (remote は `httpUrl`) を更新。`~/.gemini/config/` が存在する場合は `mcp_config.json` の `mcpServers` も同期 (ヘッダー付き remote は除外) |
| OpenCode | `${XDG_CONFIG_HOME:-~/.config}/opencode/opencode.jsonc` へ `instructions`、`model` / `agents.title.model`、`formatter` / `tool_output` / `commands`、`mcp` (`{env:VAR}` 構文) をマージ |

`./setup --check` で書き込みなしの差分レポート。管理キーは同期のたびに上書きされ、JSONC コメントは再書き込み時に保持されません（Linux / macOS では `opencode.jsonc` / `settings.json` / `mcp_config.json` の権限を `0600` に制限）。バックアップは最新 5 件まで保持し、生成物 `opencode-mode.md` はバックアップなしで上書きします。ハーネス固有の指示は `setup.py` が `${XDG_CONFIG_HOME:-~/.config}/dotagents/generated/opencode-mode.md` に自動生成し、手書きしません。

## モデルと MCP

- **モデル**: [models.json](.agents/models.json) が既定の `worker` / `review` / `title` スロットと `mode_policy` を定義します。プロジェクト固有の上書きは行わず、この既定のみを使います。
- **MCP**: [mcp.json](.agents/mcp.json) が既定サーバーを定義します。`command` (stdio) または `url` (remote) のいずれか一方を必須とし、`enabled: false` と `requires_env` 未設定のサーバーは各配布先から除去されます。

## ルールとスキル

| パス / スキル | 役割 |
| --- | --- |
| `rules/env-and-safety.md` | 日本語応答、エンコーディング、CI/エスカレーション、計測スコープ、スキーマ移行・破壊防止、契約共通化、命名・設定衛生 |
| `rules/agent-mode.md` | 既定スロット委譲、契約先行の並列分割、マイルストーン差分レビュー、モデル設定所有権 |
| `handoff` | `HANDOFF.md` によるスレッド/エディター間および圧縮・再起動時の状態引継ぎ |
| `learn` | 既知事項を除外し、非自明な制約・再発欠陥のみ最小差分で提案・承認後に反映 |
| `adversarial-audit` | 9 評価軸（分解・重複・死コード・速度・電力・バグ・セキュリティ・メモリ/容量・最新安定版）の並列重複敵対監査と回帰防止・差分収束 |
| `remote-audit` | 非同期リモートブリッジ経由のファイル単位スコープ・差分収束監査 |
| `wave-refactor` | 棚卸し・並列ローカル/リモート9軸監査・最新安定板統一・非競合バッチ実装・報告書作成・CI完了まで回す反復ウェーブ改善 |
