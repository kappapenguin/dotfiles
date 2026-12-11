---
trigger: always_on
description: Follow configured worker/review slots, batch reviews, leaf guard, and config ownership.
---

- **Slots**: follow `mode_policy` and the configured `worker` / `review` slots (`<workspace>/.agents/models[.local].json` overrides shared `models.json`).
- **Review**: review per milestone or feature batch with a fresh `review`-slot reviewer; escalate security/data-loss, architecture, public-API/schema, and visual issues to the orchestrator.
- **Leaf guard**: delegated child tasks never delegate again; finish only the assigned work.
- **Ownership**: never create or edit `.agents/models[.local].json` or shared model config unless explicitly asked; stop and ask if chat and config disagree.
- **Token budget**: search first and read narrow line ranges; edit only target files; run targeted tests while iterating and full suites once at the final gate.
- **Resources**: serialize shared build dirs, serial ports, and GPU memory; stricter project-local rules win.
