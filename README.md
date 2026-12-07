# agentcontrol

エージェント用ルールとスキルの **Single Source of Truth**。`.agents/` を編集し `scripts/sync.ps1` で各環境へ配線します。

## Global と Local

| 層 | 場所 | 役割 |
| --- | --- | --- |
| Global | このリポジトリの `.agents/` | 全プロジェクト共通の正本。編集対象はここだけ。 |
| Local | 各プロジェクト直下の `.agents/` | プロジェクト固有の上書き。Global より優先。 |

## 構成

```text
agentcontrol/
├─ .agents/
│  ├─ rules/common/ ・ rules/commander/
│  ├─ rules.json
│  └─ skills/            # 5 スキル (SKILL.md のみ)
├─ scripts/              # sync.ps1, validate.ps1
├─ AGENTS.md
├─ README.md
└─ .gitignore
```

## クイックスタート

```powershell
git clone <REPO_URL> agentcontrol
cd agentcontrol
.\scripts\sync.ps1
.\scripts\validate.ps1
```

## sync.ps1 の配線

| 対象 | 内容 |
| --- | --- |
| Antigravity | `~/.gemini/config/skills.json` / `rules.json` に `.agents/skills`、`rules/common`、`rules/commander` を登録 |
| 汎用 | `~/.agents/skills` を `<REPO>/.agents/skills` への junction に (OpenCode / VS Code / Cursor / Codex) |
| Claude | `~/.claude/skills` を同 junction に (`-SkipClaude` で省略) |
| OpenCode | `~/.config/opencode/opencode.jsonc` の `instructions` に `rules/common/*.md` のみ追加 |

`rules/commander/` は Antigravity 専用で、OpenCode の `instructions` には絶対に入れません (worker の再帰委譲を防ぐ)。

## ルールとスキル

| パス / スキル | 役割 |
| --- | --- |
| `rules/common/env-and-safety.md` | 日本語応答、PS 5.1、BOM、秘密情報、ハンドオフ、最小化 |
| `rules/commander/opencode-delegation.md` | Orchestrator と OpenCode Flash の重要度ベース分業 |
| `delegate-opencode` | OpenCode Flash への委譲 (T3 Code / CLI) |
| `review-batch` | 新規 Flash レビューワーによるバッチレビュー |
| `handoff` | `HANDOFF.md` の読み書き |
| `project-bootstrap` | プロジェクト用 `AGENTS.md` の最小生成 |
| `skill-author` | スキル / ルールの作成・更新・検証 |

## 注意
- Windows PowerShell 5.1: `&&` / `||` / 三項演算子 / `??` は使いません。`.ps1` は UTF-8 **BOM 付き**、`.md` / `.json` / `.jsonc` / `.gitignore` は UTF-8 **BOM なし**。
- `.\scripts\validate.ps1` で検証、`.\scripts\sync.ps1 -CheckOnly` で差分確認。個人ユーザー名やマシン固有パスはコミットしません (`~`、`<REPO>`、相対パス)。
