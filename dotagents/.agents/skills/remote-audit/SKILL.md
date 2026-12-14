---
name: remote-audit
description: Asynchronous remote reviewer audits via task-bridge queue (gab / MCP). Don't use for routine local reviews.
---

1. **Queue First & Sanitize**: queue the remote reviewer before slow local exploration or inventory work—strip secrets/PII/local paths (use boundary-aware redaction for short values), leak-scan every bundle before upload, create the thread (`scheduling_mode="prebook_slots"` from round 1 for multi-round flows or `"manual"` for one-shot reviews), and `submit_task`; run local prep only after kickoff. Mark `set_thread_busy` / `gab thread busy` with an ETA during slow fixes or deploys.
2. **Auto-Wait & Mention-Only Kickoff**: start background SSE waits (`gab wait --until claimed` and completion `gab wait` / `wait_for_result`) right after queuing, ask the user to send ONLY the worker mention (never generate kickoff/schedule prompts; omit `thread_id` unless multiple threads are open), and immediately notify the user once the worker claims the task.
3. **Freeze & Refill**: keep the audited tree frozen while queued or claimed; to edit early, cancel the unclaimed task first (wait if claimed), mark busy, edit, and re-submit. Request another mention-only turn if scheduled slots expire.
4. **Converge**: on SSE wake, refine prompts around remaining gaps, re-queue (new `prebook_slots` thread if `max_rounds` hit or switching from `manual`), and `close_thread` on `ZERO_REMAINING_ISSUES` / `approved`.
