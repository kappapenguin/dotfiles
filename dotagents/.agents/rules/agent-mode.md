---
trigger: always_on
description: Delegate along default worker/review slots, batch reviews, and guard config ownership.
---

- **Split**: follow the configured `mode_policy` and `worker` / `review` slots (optional `<workspace>/.agents/models[.local].json` overrides the shared `models.json` when present).
- **Delegation & review**: parent agents delegate exploration, settled implementation, and 1st-pass review to the `worker` / `review` slots. Review per milestone or feature batch with a fresh reviewer, escalating security/data-loss, architectural, public-API/schema, and visual findings to the orchestrator.
- **Leaf guard**: a task started by a parent agent does not delegate again; complete only the assigned work.
- **Ownership**: never create or edit `.agents/models.json`, `.agents/models.local.json`, or shared model config unless the user explicitly asks; if chat and config disagree, stop and ask.
- **Resources**: serialize shared build directories, serial ports, and GPU memory; stricter project-local rules win.
