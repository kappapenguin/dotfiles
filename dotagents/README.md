# dotagents

エージェント用ルールとスキルの **Single Source of Truth**。`.agents/` を編集し、リポジトリルートの `./setup dotagents` で各環境へ配布します。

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
| Gemini | `~/.gemini/` が存在する場合、`~/.gemini/GEMINI.md` のマーカー区間へ `always_on` ルールと生成モードを同期 |
| OpenCode | `${XDG_CONFIG_HOME:-~/.config}/opencode/opencode.jsonc` に `rules/*.md` の `always_on` ルールと生成モードへの `instructions`、`models.json` 由来の `model` / `agents.title.model`、`opencode.defaults.json` の `formatter` / `tool_output` / `commands` をマージ |

`./setup --check` で書き込みなしの差分レポート。`opencode.jsonc` の管理キーは同期のたびに上書きされ、JSONC コメントは再書き込み時に保持されません（Linux / macOS では権限も `0600` に制限）。`opencode.jsonc` / `GEMINI.md` のバックアップは最新 5 件まで保持し、生成物 `opencode-mode.md` はバックアップなしで上書きします。ハーネス固有の指示は `setup.py` が `${XDG_CONFIG_HOME:-~/.config}/dotagents/generated/opencode-mode.md` に自動生成し、手書きしません。

## モデル設定

- **構成**: [models.json](.agents/models.json) が既定の `worker` / `review` / `title` スロットと `mode_policy` を定義します。
- **ローカル上書き**: `${XDG_CONFIG_HOME:-~/.config}/dotagents/models.local.json` が `models.json` の同じキーを部分上書きします。

## ルールとスキル

| パス / スキル | 役割 |
| --- | --- |
| `rules/env-and-safety.md` | 日本語応答、エンコーディング、CI/エスカレーション、計測スコープ、命名・設定衛生 |
| `rules/agent-mode.md` | スロット委譲、マイルストーンレビュー、モデル設定所有権 |
| `handoff` | `HANDOFF.md` によるスレッド/エディター間の引継ぎ |
| `learn` | 既知事項を除外し、非自明な制約のみ最小差分で提案・承認後に反映 |
