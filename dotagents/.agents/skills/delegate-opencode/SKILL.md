---
name: delegate-opencode
description: OpenCode CLI wrapper, recursive loop runner, profile/runtime resolution, and visual handoff rules. Don't use inside a leaf worker.
---

- **CLI**: `./scripts/delegate-opencode.ps1 -SpecFile <path>` (Windows) / `./scripts/delegate-opencode.sh -f <path>` (POSIX); see `-Help`/`-h`. Key loop flags: `-Loop`/`--loop`, `-VerifyCommand`/`--verify` (inherits project `verify`), `-Profile`/`--profile`.
- **Precedence**: CLI -> env (`DOTAGENTS_MODEL_PROFILE`, `DOTAGENTS_WORKER_MODEL`) -> `<dir>/.agents/models.local.json` -> `<dir>/.agents/models.json` -> `${XDG_CONFIG_HOME:-~/.config}/dotagents/models.local.json` -> global `models.json` (`auto` omits `-m`; supports `extends`, `forbidden`, `executor`, `runtime`).
- **Loop & recursion guards**: refuses `main`/`master` unless `-AllowMainBranch`/`--allow-main`; `DOTAGENTS_DELEGATION_DEPTH` caps delegation at 1 hop (`worker-local`) or 0 (single-tier); hard-stops (`exit 2`) on `LOOP_STATUS: ESCALATE:` or consecutive failures; auto-starts `runtime` when `health_url` is down.
- **Local runtime invariants**: keep weights + KV within VRAM + free RAM (zero SSD swap); reuse loaded model (or zero-VRAM cloud) for auxiliary/title slots; register local providers in managed `opencode.jsonc` with explicit `limit.input` (avoid separate `opencode.json`).
- **Visual QA**: T3 Code handoff drops image attachments; workers return workspace-relative image paths for Orchestrator `read_file`.
