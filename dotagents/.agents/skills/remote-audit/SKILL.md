---
name: remote-audit
description: Use when asked for web/app Gemini or remote reviewer audits via the MCP task queue (geminiapp_bridge / gab). Don't use for routine local reviews or files with secrets.
---

1. **Connect & Queue Round 1**: pass local checks first, then use `geminiapp_bridge` MCP tools (or global `gab` CLI; reads `GAB_INTERNAL_URL` / `GAB_API_TOKEN`). Create a thread (`create_thread` / `gab thread create`, `max_duration_min=0`, `max_rounds` 3-10 as needed) and submit clean snapshot/diff files (`submit_task` / `gab submit`, `estimated_wait_sec` 180-900s, default 600s) with focused audit instructions.
2. **Manual User Kickoff (No Browser Automation)**: never use browser/DevTools MCP to launch, log in to, or drive the remote web/app UI. Give the user a concise copy-paste prompt (including `thread_id`) to manually run Round 1 in Task mode with the MCP app attached (granting persistent approval one tool at a time if any worker tool is unapproved).
3. **Schedule Timed Check-Back**: register time-based follow-ups from the worker's dedicated Task/Scheduled mode with the MCP app explicitly attached (not plain chat), following returned `next_check` (`estimated_wait_sec` / `should_reschedule`), and stop when `should_reschedule` is false or after 3 consecutive empty checks.
4. **Wait, Refine Prompts & Converge**: wait via SSE plus timeout (`gab wait` / `wait_for_result`)—never poll on short fixed-interval timers—verify every finding against local code/tests before fixing, refine the next round's prompt around remaining risk areas (security, latency, power, reliability), re-queue (opening a follow-up thread if `max_rounds` is hit), and `close_thread` on `ZERO_REMAINING_ISSUES` / `approved`.
