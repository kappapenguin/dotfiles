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
| OpenCode | `${XDG_CONFIG_HOME:-~/.config}/opencode/opencode.jsonc` に `rules.json` の非 `commander` ディレクトリにある `always_on` ルールの `instructions`、`models.json` 由来の `model` / `agents.title.model`（`"auto"` 指定時は省略して OpenCode 既定へ委任）、`opencode.defaults.json` の `formatter` / `tool_output` / `policies` をマージ。管理キーは同期のたびに上書きされ、JSONC コメントは再書き込み時に保持されません（Linux / macOS では `opencode.jsonc` と退避先 `.bak.*` の権限も `0600` に制限） |

`./setup --check` で書き込みなしの差分レポート。`rules/commander/` は Orchestrator 専用で、Antigravity の `GEMINI.md` にのみ配布し、OpenCode の `instructions` には決して入れません (worker の再帰防止)。

## モデルプロファイル & 自律再帰ループ

- **1コマンド切替**: `./setup --profile deepseek-max` / `./setup --profile local-max` / `./setup --profile auto` で `${XDG_CONFIG_HOME:-~/.config}/dotagents/models.local.json` の `active` を更新し、`GEMINI.md` と `opencode.jsonc` に即反映（git を汚しません）。
- **プロファイル (`dotagents/.agents/models.json`)**:
  - `deepseek-max`: OpenCode Go の DeepSeek へほぼ全委譲し、Orchestrator (Neon) は方針・高リスク変更・マイルストーンゲート・2回失敗/エスカレーション停止に限定。
  - `local-max`: SSD スワップゼロのローカル自律モード（Strata `Inkling-2-Mini SQ-15` 既定 / `Qwen4-35B-A3B Compact`・Ollama `Gemma 4 26B A4B` フォールバック）。独立ブランチ + 1並列 + 危険条件でハードストップし Neon がレビュー。
  - `auto`: サブスク非依存の動的選択（T3 Code は `orchestrator_capabilities`、OpenCode は既定フォールバック）。
- **不在時の自律再帰ループ**: `delegate-opencode.{ps1,sh}` に `-Loop`/`--loop` と `-VerifyCommand`/`--verify` を渡すと、毎イテレーション新規コンテキストで完了 (`LOOP_STATUS: DONE` + 検証通過) まで反復し、2回連続失敗・`LOOP_STATUS: ESCALATE:`・`main`/`master` 実行時は即ハードストップ。

## ルールとスキル

| パス / スキル | 役割 |
| --- | --- |
| `rules/common/env-and-safety.md` | 日本語応答、BOM 規約、HANDOFF.md、エスカレーション、最小主義 |
| `rules/commander/opencode-delegation.md` | Orchestrator と委譲ワーカーの重要度ベース分担（モデルは `models.json` から自動展開） |
| `delegate-opencode` | OpenCode CLI ラッパー、モデル解決・フォールバック設定、Visual QA ルール |
| `review-batch` | 新規委譲レビュアーによるバッチレビュー（`models.json` の `review` スロット参照） |
| `handoff` | スレッド/エディター間の引継ぎ (`HANDOFF.md`・T3 スレッド復元) |
