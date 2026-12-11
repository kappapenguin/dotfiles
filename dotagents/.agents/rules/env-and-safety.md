---
trigger: always_on
description: Language, encoding, workflow escalation, benchmark scope, naming, and config hygiene.
---

- Reply in Japanese.
- **Encoding**: `.ps1` = UTF-8 with BOM (CRLF); all other text/code/config = UTF-8 without BOM (LF). Write UTF-8 explicitly, never via shell defaults.
- **Workflow**: after `git push`, verify CI passes before reporting done; stop after 2 failed attempts or high-impact ambiguity with logs and 2-3 options.
- **Benchmarks**: state cold/warm and process vs app scope up front; measure a minimal platform floor before large rewrites for extreme targets.
- **Naming & docs**: do not use third-party product or trademark names in repo names, descriptions, README, comments, or commit messages unless requested; keep README to overview, features, build, and license.
- **Agent config**: omit model-known facts, tool schemas, and harness prompts; merge into existing items, prune duplicates, and keep prose vendor/model-agnostic.
