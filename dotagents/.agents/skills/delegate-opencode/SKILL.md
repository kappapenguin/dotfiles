---
name: delegate-opencode
description: Editor/CLI OpenCode wrapper, composable profile/2-tier runtime resolution, autonomous loop runner, and visual handoff rules. Don't use inside a leaf OpenCode worker.
---

- **Single run, 2-tier & editor-driven loop**: supports composable profiles (`default`, `worker-max`, `local-max`, `worker-local`, `auto`, plus custom `extends` profiles) and `audit` levels (`full`, `start-only`, `none`). In `worker-local`, Tier-1 cloud `worker` orchestrates Tier-2 local `executor` (max 1 hop, guarded by `DOTAGENTS_DELEGATION_DEPTH`; leaf workers MUST NOT re-delegate).
- **CLI usage**: `./scripts/delegate-opencode.ps1 -SpecFile <path>` (Windows) or `./scripts/delegate-opencode.sh -f <path>` (Linux/macOS); flags: `-Prompt`/`-p`, `-Loop`/`--loop`, `-VerifyCommand`/`--verify` (inherits project `verify`), `-MaxIterations`/`--max-iterations` (10), `-MaxConsecutiveFailures`/`--max-failures` (2), `-AllowMainBranch`/`--allow-main`, `-Profile`/`--profile`, `-Model`/`-m`, `-DryRun`/`--dry-run`.
- **Resolution precedence**: CLI -> env (`DOTAGENTS_MODEL_PROFILE` / `DOTAGENTS_WORKER_MODEL`) -> `<WorkingDirectory>/.agents/models.local.json` -> `<WorkingDirectory>/.agents/models.json` -> `${XDG_CONFIG_HOME:-~/.config}/dotagents/models.local.json` -> global `models.json` (`auto` omits `-m`; `forbidden`, `executor`, `runtime` inherited from resolved profile).
- **Safety & Visual QA**: refuses `main`/`master` in loop mode; enforces 1-hop max depth (`DOTAGENTS_DELEGATION_DEPTH`); auto-starts local `runtime` when unhealthy; hard-stops (`exit 2`) on `LOOP_STATUS: ESCALATE:` or consecutive failures; workers return workspace-relative image paths for Orchestrator `read_file`.
