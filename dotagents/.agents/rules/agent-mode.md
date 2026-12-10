---
trigger: always_on
description: Resolve the workspace mode, delegate along resolved slots, and batch reviews.
---

- **Mode first**: before the first substantive tool call, read `<workspace>/.agents/models.local.json` then `<workspace>/.agents/models.json`, and resolve `active` against the shared `models.json` profiles. Do this even when the task looks small.
- **Apply**: follow the resolved profile's `mode_policy` for this session. Print `mode: <profile>` once, then follow it before exploring, editing, or testing.
- **Delegation**: parent agents split work along the resolved `worker`, `review`, and `executor` slots; executor work is serialized to at most one hop. Review per milestone or feature batch with a fresh reviewer from the `review` slot, escalating security/data-loss, architectural, public-API/schema, and visual findings to the orchestrator.
- **Leaf guard**: a task started by a parent agent does not delegate again; complete only the assigned work.
- **Ownership**: never create or edit `.agents/models.json`, `.agents/models.local.json`, or shared profile config. Profile changes are user-owned (explicit user edit or the documented switch command); if chat and config disagree, stop and ask.
- **Resources**: serialize shared build directories, serial ports, and GPU memory; stricter project-local rules win.
