---
trigger: always_on
description: Default slot delegation, parallel sharding, milestone review, and config ownership.
---

- **Default workflow**: use the shared default config only (no project-local overrides); follow non-default workflows only when explicitly requested, and verify live git/task state first when resuming after interruption.
- **Delegation**: follow `mode_policy` and configured `worker` / `review` slots; never re-delegate from child tasks. Apply tiny localized edits directly; for multi-file work, freeze shared contracts (schemas, signatures, file lists) first, dispatch parallel `worker` batches with strictly disjoint write sets, and run fast targeted checks per batch.
- **Sharding & review**: shard multi-repo or large (`>8` files or `>3,000` lines) read-only scans and `review` passes into parallel repo/subsystem slices; run one fresh `review`-slot check per wave/milestone diff (not micro-batches), fix trivial findings directly, own data-loss/API/schema decisions, and run full validation/tests once before push or completion.
- **Ownership**: never create or edit `models.json` or `mcp.json` unless explicitly asked; stop and ask if chat instructions conflict with configured slots.
