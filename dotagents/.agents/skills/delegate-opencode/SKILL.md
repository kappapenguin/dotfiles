---
name: delegate-opencode
description: Editor/CLI OpenCode wrapper, per-project mode resolution, autonomous recursive loop runner, and visual handoff rules. Don't use inside an OpenCode worker.
---

- **Single run & editor-driven loop**: supports `default` (original balanced flow) plus added autonomous modes `deepseek-max` / `local-max` (start-only Neon audit; launch via T3 Code `delegate_task` or `scripts/delegate-opencode.{ps1,sh} -Loop`/`--loop` for fresh per-iteration context).
- **CLI usage**: `./scripts/delegate-opencode.ps1 -SpecFile <path>` (Windows) or `./scripts/delegate-opencode.sh -f <path>` (Linux/macOS); flags: `-Prompt`/`-p`, `-Loop`/`--loop`, `-VerifyCommand`/`--verify` (inherits project `verify`), `-MaxIterations`/`--max-iterations` (10), `-MaxConsecutiveFailures`/`--max-failures` (2), `-AllowMainBranch`/`--allow-main`, `-Profile`/`--profile`, `-Model`/`-m`, `-DryRun`/`--dry-run`.
- **Resolution precedence**: CLI -> env (`DOTAGENTS_MODEL_PROFILE` / `DOTAGENTS_WORKER_MODEL`) -> `<WorkingDirectory>/.agents/models.local.json` -> `<WorkingDirectory>/.agents/models.json` -> `${XDG_CONFIG_HOME:-~/.config}/dotagents/models.local.json` -> global `models.json` (`auto` omits `-m`; `forbidden` enforced from merged profile).
- **Safety & Visual QA**: refuses `main`/`master` in loop mode; auto-starts `strata/<id>` on demand if stopped; hard-stops (`exit 2`) on `LOOP_STATUS: ESCALATE:` or consecutive failures; workers return workspace-relative image paths for Orchestrator `read_file`.
