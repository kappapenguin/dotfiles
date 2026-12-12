---
name: remote-audit
description: Run multi-round read-only snapshot audits over the remote MCP task queue with bounded wait estimates. Don't use unless explicitly requested, or for files containing secrets.
---

1. **Queue Round 1**: pass local checks first, then create a thread (`create_thread`, `max_rounds` <= 3) and `submit_task` with clean snapshot files (`estimated_wait_sec` within server min/max bounds, default 600s).
2. **Remote Review & Timed Check-Back**: start Round 1 once on the remote worker (`claim_next_task` -> `list_task_files`/`search_task_files`/`read_task_file` -> `submit_task_result`); follow returned `next_check` (`estimated_wait_sec` / `should_reschedule`), re-checking via `claim_next_task` after the estimated wait (~10 min) and stopping immediately when `should_reschedule` is false or after 3 consecutive empty checks.
3. **Fix & Re-Queue**: wait via SSE (`gab wait` / `wait_for_result`), verify every finding against local code/tests before fixing, submit the next round diff/snapshot if findings remain, and `close_thread` on approval or round cap.
