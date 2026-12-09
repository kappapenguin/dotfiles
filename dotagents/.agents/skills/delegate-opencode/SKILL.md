---
name: delegate-opencode
description: Editor/CLI OpenCode wrapper, composable profile/runtime resolution, autonomous loop runner, and visual handoff rules. Don't use inside an OpenCode worker.
---

- **Single run & editor-driven loop**: supports composable profiles (`default`, `worker-max`, `local-max`, `auto`, plus custom `extends` profiles) and `audit` levels (`full`, `start-only`, `none`). Launch loops via T3 Code `delegate_task` or `scripts/delegate-opencode.{ps1,sh} -Loop`/`--loop` (fresh per-iteration context).
- **CLI usage**: `./scripts/delegate-opencode.ps1 -SpecFile <path>` (Windows) or `./scripts/delegate-opencode.sh -f <path>` (Linux/macOS); flags: `-Prompt`/`-p`, `-Loop`/`--loop`, `-VerifyCommand`/`--verify` (inherits project `verify`), `-MaxIterations`/`--max-iterations` (10), `-MaxConsecutiveFailures`/`--max-failures` (2), `-AllowMainBranch`/`--allow-main`, `-Profile`/`--profile`, `-Model`/`-m`, `-DryRun`/`--dry-run`.
- **Resolution precedence**: CLI -> env (`DOTAGENTS_MODEL_PROFILE` / `DOTAGENTS_WORKER_MODEL`) -> `<WorkingDirectory>/.agents/models.local.json` -> `<WorkingDirectory>/.agents/models.json` -> `${XDG_CONFIG_HOME:-~/.config}/dotagents/models.local.json` -> global `models.json` (`auto` omits `-m`; `forbidden` and `runtime` inherited from resolved profile).
- **Safety & Visual QA**: refuses `main`/`master` in loop mode; if `runtime.health_url` + `runtime.start_cmd` are configured and unhealthy, auto-starts the local runtime before running; hard-stops (`exit 2`) on `LOOP_STATUS: ESCALATE:` or consecutive failures; workers return workspace-relative image paths for Orchestrator `read_file`.
