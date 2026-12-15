---
name: wave-refactor
description: Iterative wave refactoring, structural decomposition, latest-stable alignment, dual convergence, reporting, and CI delivery. Don't use for single-file bugfixes or one-off Q&A.
---

1. **Freeze & Baseline Inventory**: record clean `<audited_sha>` per repo; collect file lines, oversized functions (`>=60-80L`), duplicate helpers, dead code, and container/CI/runtime version refs before proposing edits.
2. **Parallel Discovery (Local + Remote)**: follow `adversarial-audit` (plus `remote-audit` when a remote queue is active) across structural decomposition, deduplication, dead code, speed, power, bugs, security, memory, storage, and latest-stable alignment (drop unrequested legacy fallbacks; omit model/MCP config edits unless requested).
3. **Contract-First Cache-Friendly Batches**: freeze module split boundaries, backward-compatible facades/re-exports, schemas, and encoding contracts up front; put the identical frozen contract at the prompt prefix across parallel siblings (variable paths/lines last) to maximize KV-cache reuse, batch cohesive file groups (`<=8` files) with disjoint write-sets, mandate targeted line-range reads and quiet (`-q`) verification, and preserve strict input/bool/boundary validation.
4. **Tiered & Full Verification**: run byte-encoding + syntax + targeted tests per batch; run one full per-repo lint/test/build/compose suite on the integrated wave diff without skipped or weakened assertions.
5. **Dual Diff-First Convergence**: re-verify touched surfaces and diffs via fresh sharded `review` slots and compact `<48` KB remote diff packets until both emit `ZERO_REMAINING_ISSUES`; resolve disagreements on code proof and re-verify modified targets.
6. **Report, Commit & CI Gate**: write a leak-free, gitignored `WAVE_REPORT.md` at the repo root (prior review severity counts, changes made, root-cause fixes needed, open concerns); omit unrequested third-party product names from commits/docs, close audit threads, commit cleanly per repo, push tracked branches, watch CI until green, and continue next wave from the new clean HEAD when deeper optimization is requested.
