---
name: local-autonomous-dev
description: Opt-in local-model autonomous dev loop (plan, implement, verify, adversarial review). Don't use for default cloud sessions or one-off Q&A.
---

1. **Discovery (`<=2` turns)**: record `git rev-parse --verify HEAD` + `git status --short` (else `NO_GIT_BASELINE` + file list; never `git init` unasked) and detect verify commands from `AGENTS.md`/`CLAUDE.md` or project manifest. Query `codebase-memory-mcp` (`list_projects` -> `index_repository` if missing -> `search_graph` [never combine `query`+`semantic_query`], `trace_path(direction="inbound")`, `get_file_outline`) + parallel `<=200`L `read`s without duplicate calls; shard `>6`-file work into `<=6`-file contracts.
2. **Docs & UI**: use `rustxng` for external specs and `playwright` strictly for `localhost`/DOM checks (`browser_close` immediately). Pair semantic UI fg/bg tokens (`>=4.5:1` contrast; no dark text on dark `*_LIGHT` surfaces) and forbid blocking GUI launches.
3. **Implement (`local-coder`)**: delegate one contract serially with verify commands; verify real edits via pre/post `git status`/`git diff --stat` (or mtimes), refresh `index_repository` once, and do not re-run green suites.
4. **Staged 9-Axis Review (`local-reviewer`)**: converge fast read-only passes on changed paths + direct callers/callees/twins/contracts (strip intent/rationale/prior findings/claimed tests; search/outline-first, no bulk test reads or rescanning enforced mechanical checks, `<=8` `[P0]`-`[P2]`/round) to 0, then pass one fresh context-free full-repo 9-axis gate (repo root only; ignore `.handoff/` and `.reports/`; loop back on findings) across Decomposition, Contracts, Dead Code, Speed, Power/Lifecycle, Edge Cases/Encoding/UI Contrast, Security, Zero-Swap Memory, and Tests.
5. **Exit**: on `ZERO_REMAINING_ISSUES` with green checks (or hard-stop: 2 identical failures, destructive/ambiguous scope, or round 5), emit **ZERO tool calls** and output the final Japanese summary as plain text.
