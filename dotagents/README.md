# dotagents

エージェント用ルールとスキルの **Single Source of Truth**。`.agents/` を編集し、リポジトリルートの `./setup dotagents` で各環境へ配布します。プロジェクト直下の `.agents/` はローカル上書きとして Global より優先されます。

## 構成

```text
dotagents/
├─ .agents/            # rules/common/ · rules/commander/ · rules.json
│                      # opencode.defaults.json · hooks/session-start.mjs
│                      # skills/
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
| Antigravity | `~/.gemini/GEMINI.md` へ `always_on` ルールを管理ブロックとして同期し、`~/.gemini/config/skills.json`・`hooks.json`（条件付きルールがある場合は `rules.json` も）を生成して `SessionStart` で Git 状態と `HANDOFF.md` を 0 ターン注入 |
| 共通 | `~/.agents/skills` に `<REPO>/dotagents/.agents/skills` へのリンクを作成 (OpenCode / VS Code / Cursor / Codex) |
| Claude | `~/.claude/skills` にリンクを作成 (`--skip-claude` で省略) |
| OpenCode | `${XDG_CONFIG_HOME:-~/.config}/opencode/opencode.jsonc` に `rules.json` の非 `commander` ディレクトリにある `always_on` ルールの `instructions`、既定の `model` / `formatter` / `tool_output` / `agents`、`delegate-opencode` と `review-batch` の非表示 (`policies`) をマージ。管理キー (`model` / `formatter` / `tool_output` / `agents.*` / 該当する `policies`) は同期のたびに `opencode.defaults.json` の値で上書きされ、JSONC コメントは再書き込み時に保持されません（Linux / macOS では `opencode.jsonc` と退避先 `.bak.*` の権限も `0600` に制限） |

`./setup --check` で書き込みなしの差分レポート。`rules/commander/` は Orchestrator 専用で、Antigravity の `GEMINI.md` にのみ配布し、OpenCode の `instructions` には決して入れません (worker の再帰防止)。

## ルールとスキル

| パス / スキル | 役割 |
| --- | --- |
| `rules/common/env-and-safety.md` | 日本語応答、BOM 規約、HANDOFF.md、エスカレーション、最小主義 |
| `rules/commander/opencode-delegation.md` | Orchestrator と OpenCode Flash の重要度ベース分担 |
| `delegate-opencode` | OpenCode Flash への委譲 (T3 Code / CLI) とバックアップモデル |
| `review-batch` | 新規 Flash レビュアーによるバッチレビュー |
| `handoff` | スレッド/エディター間の引継ぎ (`HANDOFF.md`・T3 スレッド復元) |
