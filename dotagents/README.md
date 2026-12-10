# dotagents

エージェント用ルールとスキルの **Single Source of Truth**。`.agents/` を編集し、リポジトリルートの `./setup dotagents` で各環境へ配布します。プロジェクト直下の `.agents/` はローカル上書きとして Global より優先されます。

## 構成

```text
dotagents/
├─ .agents/            # rules/common/ · rules/commander/ · rules.json
│                      # models.json · opencode.defaults.json
│                      # hooks/session-start.mjs · skills/
├─ AGENTS.md · README.md
```

## 使い方

**Node.js** が必要です（`SessionStart` フック `hooks/session-start.mjs` の実行用）。

```bash
# リポジトリルート (dotfiles/) から実行
./setup dotagents      # 配布 (既存ファイルは *.bak.<timestamp> に退避)
./setup --validate     # 全チェック
```

## 配布先

| 対象 | 内容 |
| --- | --- |
| Antigravity | `~/.gemini/GEMINI.md` へ `always_on` ルールを管理ブロックとして同期（`models.json` + ローカル上書きの変数を自動展開）し、`~/.gemini/config/skills.json`・`hooks.json`（条件付きルールがある場合は `rules.json` も）を生成して `SessionStart` で Git 状態と `HANDOFF.md` を 0 ターン注入 |
| 共通 | `~/.agents/skills` に `<REPO>/dotagents/.agents/skills` へのリンクを作成 (OpenCode / VS Code / Cursor / Codex) |
| Claude | `~/.claude/skills` にリンクを作成 (`--skip-claude` で省略) |
| OpenCode | `${XDG_CONFIG_HOME:-~/.config}/opencode/opencode.jsonc` に `rules.json` の非 `commander` ディレクトリにある `always_on` ルールの `instructions`、`models.json` 由来の `model` / `agents.title.model`（`"auto"` 指定時は省略して OpenCode 既定へ委任）、`opencode.defaults.json` の `formatter` / `tool_output` / `commands` (`/learn`) / `policies` をマージ。管理キーは同期のたびに上書きされ、JSONC コメントは再書き込み時に保持されません（Linux / macOS では `opencode.jsonc` と退避先 `.bak.*` の権限も `0600` に制限） |

`./setup --check` で書き込みなしの差分レポート。`rules/commander/` は Orchestrator 専用で、Antigravity の `GEMINI.md` にのみ配布し、OpenCode の `instructions` には決して入れません (worker の再帰防止)。モード解決と profile 所有権は `rules/common/agent-mode.md` が担当し、OpenCode/T3 でも必ず読まれます。

## モデルプロファイル & プロジェクト別自律ループ

- **プロジェクト別切替 (最優先)**: 各プロジェクト直下に `.agents/models.json`（個人上書きは git 管理外の `.agents/models.local.json`）で `active` / `audit` / `verify` / `runtime` / 個別スロットを自由に組み合わせ可能（未配置時はグローバル既定 `default`）。
- **グローバル切替**: `./setup --profile default` / `worker-max` / `local-max` / `worker-local` / `auto` で `${XDG_CONFIG_HOME:-~/.config}/dotagents/models.local.json` を更新し、`GEMINI.md` と `opencode.jsonc` に即反映（git を汚しません）。
- **プロファイル (`dotagents/.agents/models.json`, `extends` 継承・`audit` 独立設定対応)**:
  - `default` *(既定・従来フロー / `audit: full`)*: Orchestrator が設計・コア変更・最終ゲートを担当し、定型実装・1次レビューをワーカーへ委譲。
  - `worker-max` *(追加1 / `extends: default`, `audit: start-only`)*: クラウドワーカーへほぼ全委譲。モデル差し替え時は `default` の1箇所変更だけで連動。
  - `local-max` *(追加2 / `audit: start-only`)*: SSD スワップゼロのローカル自律ループ（汎用 `runtime.health_url` + `runtime.start_cmd` で自動起動）。探索・実装・テストはローカル worker、設計・コア変更・最終ゲートは Orchestrator。
  - `worker-local` *(追加3 / `extends: local-max`, `audit: start-only`)*: 2段構成。クラウド `worker` が設計・分割・レビューを担当し、重い実装をローカル `executor` へ 1-hop 委譲（深度ガード `DOTAGENTS_DELEGATION_DEPTH` で無限再帰防止）。
  - `auto` *(`audit: full`)*: サブスク非依存の動的選択（`orchestrator_capabilities` / OpenCode 既定）。
- **エディターからの再帰ループ**: T3 Code では 1 回の `delegate_task`（または `-Loop`）、Antigravity では `delegate-opencode.{ps1,sh} -Loop` / `--loop` で毎イテレーション新規コンテキスト実行。2回連続失敗・`LOOP_STATUS: ESCALATE:`・`main`/`master` 実行時は即停止。

## ルールとスキル

| パス / スキル | 役割 |
| --- | --- |
| `rules/common/env-and-safety.md` | 日本語応答、BOM 規約、HANDOFF.md、エスカレーション、最小主義 |
| `rules/common/agent-mode.md` | 作業前のモード解決、profile の所有権（書き換え禁止）、leaf ガード |
| `rules/commander/opencode-delegation.md` | Orchestrator と委譲ワーカーの重要度ベース分担（モデルは `models.json` から自動展開） |
| `delegate-opencode` | OpenCode CLI ラッパー、モデル解決・フォールバック設定、Visual QA ルール |
| `review-batch` | 新規委譲レビュアーによるバッチレビュー（`models.json` の `review` スロット参照） |
| `handoff` | スレッド/エディター間の引継ぎ (`HANDOFF.md`・T3 スレッド復元) |
| `learn` | 会話の学びをルール／スキル更新案として提案・承認後に反映（全環境共通 `/learn`） |
