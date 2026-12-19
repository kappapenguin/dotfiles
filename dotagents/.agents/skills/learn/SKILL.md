---
name: learn
description: Distill user corrections and reusable ops into gated diffs. Don't use for code, bugs, docs, or .handoff/.
disable-model-invocation: true
---

1. **Filter (Default NOOP)**: inspect explicit args, user preference/workflow corrections, and reusable ops. Drop code bugs, test failures, review/audit findings, model-known facts (even if discussed in chat), repo/config/tool-inferable facts, already machine-enforced rules, local paths, and secrets/PII. Keep only 1-3 non-obvious preferences or custom procedures a fresh agent reading repo + config would still miss; if 0, reply `NOOP: <reason>` on one line and stop.
2. **Route**: edit SSOT in the narrowest layer: (1) validator/linter/hook/`permissions.deny`/script over prose, (2) repo `AGENTS.md` for single-repo quirks, (3) `SKILL.md` (`Don't use for...`), (4) `rules/*.md` (`always_on`, prune/replace first, bare imperatives without rationale).
3. **Gate**: unless asked to apply, output `#1`..`#N` before writing with only `Target` (path, layer, delta), `Why` (1-line trigger), and `Diff` (unified diff).
4. **Apply**: sync `dotagents/README.md`; pass `./setup dotagents`, `--validate`, and `--test`.
