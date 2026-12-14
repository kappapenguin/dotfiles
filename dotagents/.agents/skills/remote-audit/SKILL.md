---
name: remote-audit
description: Asynchronous remote reviewer audits via task-bridge queue (gab / MCP). Don't use for routine local reviews or unredacted files with secrets.
---

1. **Sanitize & Queue**: pass local checks first; strip secrets/PII/local paths, scan every bundle for leaks before upload, and queue (`create_thread` with default `scheduling_mode="manual"` unless an automated loop is explicitly requested, then `submit_task`). Call `set_thread_busy` / `gab thread busy` with an ETA during slow fixes or deploys.
2. **Auto-Wait & Mention-Only Kickoff**: immediately start background SSE wait (`gab wait` / `wait_for_result`) right after queuing, then ask the user to send ONLY the bridge worker mention (never generate kickoff or schedule-booking prompts; omit `thread_id` unless disambiguating multiple open threads).
3. **Freeze & Refill**: keep the audited tree frozen while any round is queued or claimed; to edit early, atomically cancel the unclaimed task first (wait for completion if already claimed), mark thread busy, edit, and re-submit. Request another mention-only turn if scheduled slots expire.
4. **Converge**: never poll on short timers; once the background SSE wait wakes, verify findings against code/tests, refine prompts around remaining gaps, re-queue (new thread if `max_rounds` hit), and `close_thread` on `ZERO_REMAINING_ISSUES` / `approved`.
