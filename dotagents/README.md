# dotagents

エージェント用ルールとスキルの **Single Source of Truth**。`.agents/` を編集し、リポジトリルートの `./setup dotagents` で各環境へ配布します。プロジェクト直下の `.agents/` はローカル上書きとして Global より優先されます。

## 構成

```text
dotagents/
├─ .agents/
│  ├─ rules/*.md              # 汎用 always_on ルール (manifest なしで全走査)
│  ├─ skills/<id>/SKILL.md    # 汎用スキル
│  ├─ models.json             # 既定モデルスロット / 方針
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
| OpenCode / T3 | `${XDG_CONFIG_HOME:-~/.config}/opencode/opencode.jsonc` に `rules/*.md` の `always_on` ルールと生成モードへの `instructions`、`models.json` 由来の `model` / `agents.title.model`、`opencode.defaults.json` の `formatter` / `tool_output` / `commands` をマージ |

`./setup --check` で書き込みなしの差分レポート。`opencode.jsonc` の管理キーは同期のたびに上書きされ、JSONC コメントは再書き込み時に保持されません（Linux / macOS では権限も `0600` に制限）。ハーネス固有の指示は `setup.py` が `${XDG_CONFIG_HOME:-~/.config}/dotagents/generated/opencode-mode.md` に自動生成し、手書きしません。

## モデル設定

- **構成**: [models.json](.agents/models.json) が既定の `worker` / `review` / `title` スロットと `mode_policy` を定義します。
- **ローカル上書き**: プロジェクト直下の `.agents/models.json` / `.agents/models.local.json`、または `${XDG_CONFIG_HOME:-~/.config}/dotagents/models.local.json` で同じキーを部分上書きできます。

## ルールとスキル

| パス / スキル | 役割 |
| --- | --- |
| `rules/env-and-safety.md` | 日本語応答、エンコーディング、実行と検証、エスカレーション、数値目標、命名 |
| `rules/agent-mode.md` | モード解決、スロット単位の委譲、バッチレビュー、leaf ガード、profile 所有権、共有リソース |
| `handoff` | `HANDOFF.md` によるスレッド/エディター間の引継ぎ |
| `learn` | 会話の学びをルール／スキル更新案として提案・承認後に反映 |
