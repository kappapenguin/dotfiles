---
name: remote-audit
description: Async remote audit via task-bridge queue. Don't use for local reviews.
---

1. **Bundle & Queue Early**: close finished/superseded threads (`<=1` open per stream) and queue before slow local scans. Strip secrets/PII/local paths (boundary-aware for short values), leak-scan every bundle, and exclude lockfiles, generated blobs, and untouched mega-tests—attach per-file modules plus a compact repo/test inventory (no concatenated dumps). Create the thread (`prebook_slots` from round 1 for multi-round, `manual` for one-shot), submit via repo-venv `gab submit --file` (avoid global shims) or `submit_task` with an `artifacts_json` string (never `artifacts` array), and verify `artifact_count` and `size_bytes > 0`.
2. **Wait, Overlap & Recover**: start background SSE waits (`gab wait --until claimed` and `gab wait`), persist `thread_id`/`task_id`/`<audited_sha>` (`HANDOFF.md` if active), ask the user ONLY for the worker mention (no kickoff/schedule prompts; omit `thread_id` unless `>1` open), notify on claim, and overlap local read-only shards. Refresh `set_thread_busy` / `gab thread busy` ETA before expiry; after compaction/restart, check live status and re-attach `gab wait`.
3. **Freeze**: keep the audited tree frozen while queued or claimed; to edit early, cancel if unclaimed (wait if claimed), mark busy, edit, and resubmit. Request a mention-only turn if slots expire.
4. **Diff-First & Close**: on SSE wake, refine prompts around gaps and upload `<48` KB Round 2+ diff bundles (`git diff <audited_sha>..HEAD`, touched context, verification summary; full files only for new/expanded modules). Open a new `prebook_slots` thread if `max_rounds` hits or switching from `manual`; `close_thread` immediately on `ZERO_REMAINING_ISSUES` / `approved`.
