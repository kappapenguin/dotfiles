---
name: learn
description: Capture session corrections as minimal, approval-gated rule/skill updates. Don't use for routine coding, README docs, or HANDOFF.md.
---

1. **Filter**: keep only non-obvious, durable constraints from arguments or recent turns; drop one-off fixes, model-known facts, shell/harness quirks, and secrets/paths. Stop if empty.
2. **Route (SSOT)**: repo-specific -> workspace (`AGENTS.md`, `.agents/{rules,skills}/`); cross-repo -> `dotagents/.agents/{rules,skills}/`. Merge into existing items and prune duplicates.
3. **Gate**: show target path, rationale, and exact diff; wait for explicit approval before writing.
4. **Apply**: edit SSOT only, sync shared config, and run validation/tests.
