---
name: delegate-opencode
description: Standalone OpenCode CLI wrapper, recursive autonomous loop runner, profile/model resolution, and visual handoff rules. Don't use inside an OpenCode worker.
---

- **Single run (outside T3 Code)**: `./scripts/delegate-opencode.ps1 -SpecFile <path>` (Windows) or `./scripts/delegate-opencode.sh -f <path>` (Linux/macOS); accepts `-Prompt`/`-p`, `-Profile`/`--profile`, `-Model`/`-m`, `-DryRun`/`--dry-run`, `-Help`/`-h`.
- **Recursive autonomous loop** (unattended completion): add `-Loop`/`--loop` with `-VerifyCommand`/`--verify "<cmd>"`, `-MaxIterations`/`--max-iterations <N>` (default `10`), `-MaxConsecutiveFailures`/`--max-failures <N>` (default `2`). Spawns a fresh worker each iteration (zero KV/context rot), refuses `main`/`master` unless `-AllowMainBranch`/`--allow-main`, enforces real verify exit code before accepting `LOOP_STATUS: DONE`, and hard-stops (`exit 2`) on `LOOP_STATUS: ESCALATE:` or consecutive failures for Orchestrator (Neon) review.
- **Profile & model resolution**: `-Profile`/`--profile` -> `DOTAGENTS_MODEL_PROFILE` -> `models.local.json` `active` -> `models.json` `active`; model: `-Model`/`-m` -> `DOTAGENTS_WORKER_MODEL` -> profile `worker.model` (`auto` omits `-m`; `forbidden` enforced from merged profile). Serialize GPU VRAM for `local-max`.
- **Visual QA**: T3 Code handoff drops image attachments; require workers to return workspace-relative image paths for Orchestrator `read_file`.
