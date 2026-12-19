---
name: local-autonomous-dev
description: Opt-in local-model autonomous dev loop (plan, implement, verify, adversarial review). Don't use for default cloud sessions or one-off Q&A.
---

1. **Discovery (`<=2` turns)**: record `HEAD` + `git status --short` (else `NO_GIT_BASELINE` + file list; never `git init` unasked) and verify commands from `AGENTS.md`/manifest. Query `codebase-memory-mcp` (`list_projects` -> `index_repository` if missing -> `search_graph` [never combine `query`+`semantic_query`], `trace_path(direction="inbound")`, `get_file_outline`); shard `>6`-file work into `<=6`-file contracts.
2. **Tools & UI**: use `rustxng` for external specs and `playwright` only for `localhost`/DOM checks (`browser_close` immediately). No dark text on dark `*_LIGHT` surfaces; no blocking GUI launches.
3. **Implement (`local-coder`)**: delegate one contract serially; confirm real edits via `git status`/`git diff --stat` (or mtimes) and refresh `index_repository` once.
4. **Review (`local-reviewer`)**: follow `adversarial-audit` context-free rules (ignore `.handoff/`, `.reports/`, and `.secrets/`): converge changed paths + direct callers/callees/twins/contracts to 0, then pass one fresh full-repo 9-axis gate (repo root only; loop back on findings).
5. **Exit**: on `ZERO_REMAINING_ISSUES` with green checks (or hard-stop: 2 identical failures, destructive/ambiguous scope, or round 5), emit **ZERO tool calls** and output the final Japanese summary as plain text.
