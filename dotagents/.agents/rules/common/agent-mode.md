---
trigger: always_on
description: Resolve the workspace mode before work; profile files are user-owned.
---

- **Mode first**: before the first substantive tool call, read `<workspace>/.agents/models.local.json` then `<workspace>/.agents/models.json`, and resolve `active` against the dotagents `models.json` profiles. Do this even when the task looks small.
- **Apply**: follow the resolved profile's `mode_policy` for this session. Print `mode: <profile>` once, then follow it before exploring, editing, or testing.
- **Leaf guard**: if a parent agent started this task, do the assigned work and nothing further.
- **Ownership**: never create or edit `.agents/models.json`, `.agents/models.local.json`, or `.agents/rules.json`. Profile changes are user-owned (`./setup --profile <name>` or an explicit user edit); if chat and config disagree, stop and ask.
