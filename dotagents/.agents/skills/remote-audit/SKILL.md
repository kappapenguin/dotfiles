---
name: remote-audit
description: Run multi-round read-only snapshot audits over the remote MCP task queue with bounded wait estimates. Don't use unless explicitly requested, or for files containing secrets.
---

1. **Queue Round 1**: pass local checks first, create a thread (`create_thread`, `max_rounds` <= 3, leave `max_duration_min=0`), and `submit_task` with clean snapshot files (`estimated_wait_sec` within server min/max bounds, default 600s).
2. **Pre-Approve & Run Round 1**: run unapproved worker MCP tools (`claim_next_task`, file tools, `submit_task_result`) interactively one step at a time and grant persistent tool approval before batching or scheduling.
3. **Schedule Timed Check-Back**: register time-based follow-ups from the worker's dedicated scheduled/task mode with the MCP app explicitly attached (not plain chat), using returned `next_check` (`estimated_wait_sec` / `should_reschedule`), and stop when `should_reschedule` is false or after 3 consecutive empty checks.
4. **Wait, Fix & Re-Queue**: wait for remote submissions via SSE plus timeout (`gab wait` / `wait_for_result`)—never poll on short fixed-interval timers—verify every finding against local code/tests before fixing, submit the next round diff/snapshot if findings remain, and `close_thread` on approval or round cap.
