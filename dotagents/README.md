# dotagents

エージェント用ルール・スキル・MCP 設定の **Single Source of Truth**。`.agents/` を編集し、リポジトリルートの `./setup dotagents` で各環境へ配布します。

## 構成

```text
dotagents/
├─ .agents/
│  ├─ rules/*.md              # 汎用 always_on ルール (全走査)
│  ├─ skills/<id>/SKILL.md    # 汎用スキル
│  ├─ local/*.md              # オプトイン 100% ローカル専用プロンプト
│  ├─ models.json             # 既定モデルスロット / 方針
│  ├─ local-mode-models.template.json       # オプトイン 100% ローカル専用スロット / Zero-Swap 予算 / ローカル MCP 許可リスト
│  ├─ mcp.json                # 既定 MCP サーバー (stdio / remote)
│  └─ opencode.defaults.json  # formatter · tool_output · commands
├─ app-skills/app-handoff/SKILL.md # デスクトップ AI アプリ登録用スキル (ファイル越しレビュー/編集)
├─ local-dev.sh · local-dev.ps1 # オプトイン 100% ローカル推論サーバー起動・検証・ベンチ管理
├─ AGENTS.md · README.md
```

## 使い方

```bash
# リポジトリルート (dotfiles/) から実行
./setup dotagents      # 配布 (既存は *.bak.<timestamp> に最大5件退避)
./setup --check        # 書き込みなしの差分確認
./setup --validate     # 全チェック
```

## 配布先

| 対象 | 内容 |
| --- | --- |
| 共通 | `~/.agents/skills` -> `<REPO>/dotagents/.agents/skills` のリンク |
| Claude | `~/.claude/skills` リンク、`CLAUDE.md` マーカー区間へ `always_on` ルールと生成モードを同期、`settings.json` へ秘密ファイル拒否ルール (`permissions.deny`) を非破壊マージ (`--skip-claude` で全省略) |
| Gemini | `~/.gemini/` 存在時、`GEMINI.md` マーカー区間へ `always_on` ルールと生成モードを同期し、`settings.json` の `mcpServers` (remote は `httpUrl`) を更新。`~/.gemini/config/` 存在時は `mcp_config.json` の `mcpServers` も同期 (ヘッダー付き remote は除外) |
| OpenCode | `${XDG_CONFIG_HOME:-~/.config}/opencode/opencode.jsonc` へ `instructions`、`model` / `agents.title.model`、`formatter` / `tool_output` / `commands`、`mcp` (`{env:VAR}` 構文)、ローカル `provider` をマージし、`~/.local/bin/local-dev`（Windows は `.cmd`）と `generated/{opencode-mode.md,opencode-local-mode.md,opencode.local.jsonc}` を生成 |

管理キーは同期ごとに上書きされ、JSONC コメントは保持されません（Linux / macOS では `opencode.jsonc` / `settings.json` / `mcp_config.json` を `0600` に制限）。ハーネス固有指示は `setup.py` が `${XDG_CONFIG_HOME:-~/.config}/dotagents/generated/opencode-mode.md` に自動生成します（バックアップなし上書き・手書き禁止）。

## モデルと MCP

- **モデル**: [models.json](.agents/models.json) が既定スロットを定義。[local-mode-models.template.json](.agents/local-mode-models.template.json) は指定時のみ使う 100% ローカル構成を `generated/opencode.local.jsonc` へ出力（サーバー管理: `local-dev` または `./dotagents/local-dev.sh` [Windows は `local-dev.ps1`] の引数なし起動 / `--doctor` / `--provision --pull` / `--sync-basalt-config` / `--bench` / `--stop`、起動: `OPENCODE_CONFIG="${XDG_CONFIG_HOME:-$HOME/.config}/dotagents/generated/opencode.local.jsonc" opencode`、自律ループ: `/local-loop`）。
- **MCP**: [mcp.json](.agents/mcp.json) が既定サーバーを定義（`command` または `url` の一方必須。`enabled: false` と `requires_env` 未設定は除外）。
  - 既定: `rustxng` (メタ検索・Markdown 本文抽出・`rustxng` バイナリ必須) / `playwright` (隔離ヘッドレスブラウザ・2分自動終了) / `codebase-memory-mcp` (ローカルコード検索・知識グラフ)。
  - ローカル専用モード (= 100% ローカル LLM 推論): `local-mode-models.template.json` の `runtime.mcp_servers` に列挙した 3 MCP を有効化し、リスト外は `disabled` 化（完全オフライン限定時は `["codebase-memory-mcp"]` に絞れます。初回のみ `npx playwright install chromium` 推奨）。

## ルールとスキル

| パス / スキル | 役割 |
| --- | --- |
| `rules/env-and-safety.md` | 日本語応答、エンコーディング、CI/非追跡（`.handoff/`・`.reports/`・`.secrets/`）、結果引用、保存形式移行、構造・計測 |
| `rules/agent-mode.md` | 既定スロット委譲、自然境界分割（`<=8`/波）・共有契約/薄型集約、検索先導読取、段階レビュー（差分＋影響境界、横断/節目は全体ゲート追加）、設定所有権 |
| `handoff` | `.handoff/session.md` によるスレッド/エディター間および圧縮・再起動時の状態引継ぎ |
| `learn` | ユーザー訂正・再利用運用手順の抽出（既定 NOOP・バグ対象外）と機械強制／狭スコープ優先の承認制差分反映 |
| `adversarial-audit` | 9 評価軸（分解・重複・死コード・速度・電力・バグ・セキュリティ・メモリ/容量・最新安定版）の初回全体監査・影響範囲高速収束・独立2体全体最終ゲート |
| `app-handoff` | `.handoff/task.md` 越しのデスクトップアプリ連携（編集・設計依頼／4段階収束監査とダブルチェック最終ゲート） |
| `wave-refactor` | 棚卸し・ローカル/アプリ9軸全体監査・契約共有/薄型集約バッチ改修・`.reports/wave-report.md` 作成・CI完了までの反復ウェーブ改善 |
| `local-autonomous-dev` | オプトイン 100% ローカル自律改善ループ（計画・実装・検証・差分高速収束＋文脈排除の全体最終監査） |
