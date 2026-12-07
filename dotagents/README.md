# dotagents

エージェント用ルールとスキルの **Single Source of Truth**。`.agents/` を編集し `scripts/sync.ps1` で各環境へ配布します。プロジェクト直下の `.agents/` はローカル上書きとして Global より優先されます。

## 構成

```text
dotagents/
├─ .agents/            # rules/common/ · rules/commander/ · rules.json
│                      # opencode.defaults.json · hooks/session-start.mjs
│                      # skills/  (3 スキル)
├─ scripts/            # _common.ps1, sync.ps1, sync.sh, validate.ps1
├─ AGENTS.md · README.md · .gitignore
```

## 使い方

```powershell
git clone <REPO_URL> dotagents; cd dotagents
.\scripts\sync.ps1      # 配布 (既存ファイルは *.bak に退避)
.\scripts\validate.ps1  # 全チェック
```

Linux/macOS では `./scripts/sync.sh` を使用します。

## sync.ps1 の配布先

| 対象 | 内容 |
| --- | --- |
| Antigravity | `~/.gemini/config/skills.json` / `rules.json` に加え、`hooks.json` の `SessionStart` で Git 状態と `HANDOFF.md` を 0 ターンで自動注入 |
| 共通 | `~/.agents/skills` に `<REPO>/.agents/skills` への junction を作成 (OpenCode / VS Code / Cursor / Codex) |
| Claude | `~/.claude/skills` に junction を作成 (`-SkipClaude` で省略) |
| OpenCode | `~/.config/opencode/opencode.jsonc` に `rules/common/*.md` の `instructions`、既定の model / `tool_output` / `agents`、`delegate-opencode` 非表示 (`policies`) をマージ |

`-CheckOnly` で書き込みなしの差分レポート。`rules/commander/` は Antigravity 専用で、OpenCode の `instructions` には決して入れません (worker の再帰防止)。

## ルールとスキル

| パス / スキル | 役割 |
| --- | --- |
| `rules/common/env-and-safety.md` | 日本語応答、BOM 規約、HANDOFF.md、エスカレーション、最小主義 |
| `rules/commander/opencode-delegation.md` | Orchestrator と OpenCode Flash の重要度ベース分担 |
| `delegate-opencode` | OpenCode Flash への委譲 (T3 Code / CLI) とバックアップモデル |
| `review-batch` | 新規 Flash レビュアーによるバッチレビュー |
| `handoff` | スレッド/エディター間の引継ぎ (`HANDOFF.md`・T3 スレッド復元) |
