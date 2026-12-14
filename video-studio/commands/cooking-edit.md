---
description: Edit one of your cooking clips with MiniMax H3 (reference-to-video)
argument-hint: <path to clip> <what to change>
---

Use the `video-studio` skill. Request: $ARGUMENTS

1. Parse the clip path and the requested change. Call `h3_reference_edit` with `dry_run=true` (`videos=[path]`, `instruction` = the change, `resolution=768P`). This probes the clip without sending anything.
2. If the clip is longer than 15 s (or the tool reports a problem), show the clip's duration and **ask which part to use**, then repeat the dry run with `trim=[{"start_s":..,"end_s":..}]`.
3. Show the estimate (input seconds + output seconds, plus any reference images) and note any re-encode the tool will do. Ask for confirmation.
4. On a clear yes, call `h3_reference_edit` again without `dry_run` (add `confirm=true` only if the cost is above the threshold and the user agreed). If it returns a `job_id` with status running, offer to `check_job` shortly.
5. Report the output path and actual cost. The source clip is never modified.
