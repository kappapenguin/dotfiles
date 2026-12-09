---
name: delegate-opencode
description: Editor/CLI OpenCode wrapper, per-project mode resolution, autonomous recursive loop runner, and visual handoff rules. Don't use inside an OpenCode worker.
---

- **Editor-driven loop (T3 Code / Antigravity)**: Orchestrator (Neon) performs a **start-only audit** (goal, verify command, isolated branch/worktree, project mode in `<workspace>/.agents/models[.local].json`), then launches either a single self-contained `delegate_task` (T3 Code) or `scripts/delegate-opencode.{ps1,sh} -Loop` / `--loop` (for fresh per-iteration context / `local-max` zero-SSD-swap).
- **CLI usage**: `./scripts/delegate-opencode.ps1 -SpecFile <path>` (Windows) or `./scripts/delegate-opencode.sh -f <path>` (Linux/macOS); add `-Loop`/`--loop`, `-VerifyCommand`/`--verify "<cmd>"` (auto-inherited from project `verify` if omitted), `-MaxIterations`/`--max-iterations <N>` (10), `-MaxConsecutiveFailures`/`--max-failures <N>` (2), `-AllowMainBranch`/`--allow-main`, `-Profile`/`--profile`, `-Model`/`-m`, `-DryRun`/`--dry-run`.
- **Per-project & model precedence** (highest wins): CLI flag -> env (`DOTAGENTS_MODEL_PROFILE` / `DOTAGENTS_WORKER_MODEL`) -> `<WorkingDirectory>/.agents/models.local.json` -> `<WorkingDirectory>/.agents/models.json` -> `${XDG_CONFIG_HOME:-~/.config}/dotagents/models.local.json` -> global `models.json`. `auto` omits `-m`; `forbidden` enforced from merged profile; serialize GPU VRAM for `local-max`.
- **Loop safety & Visual QA**: refuses `main`/`master` by default; auto-starts `strata/<id>` on demand via `strata runtime start --profile <id> --wait 180` if `127.0.0.1:8080/health` is down; hard-stops (`exit 2`) on `LOOP_STATUS: ESCALATE:` or consecutive failures; workers return workspace-relative image paths for Orchestrator `read_file`.
