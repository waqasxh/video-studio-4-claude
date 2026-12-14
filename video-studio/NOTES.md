# NOTES: deviations from the spec and verified API facts

Docs checked on **2026-11-25** (fetched live; the plugin/marketplace manifest schema was *not* re-fetched, see the last section).

## Deviations from the spec

1. **`.mcp.json` uses `uv run --project`, not `--directory`.** `--directory` changes the server's working directory, which would make the relative `output_dir = "./videos"` land inside the plugin folder instead of the user's project.
2. **MiniMax content types.** Reference media use `type: "video_url"` / `"audio_url"` (with `role: reference_video` / `reference_audio`), not `type: "reference_video"`. Images always use `type: "image_url"`.
3. **`generate_audio` defaults to `true` in the API** (the spec's config sets `false`). The server always sends the value explicitly.
4. **`h3_upscale` not implemented.** `POST /v2/video_regeneration` needs either whitelist access (`source_task_id` mode) or the original prompt + inputs again (`base_video` mode), so there is no clean standalone endpoint. Prices are noted: $0.05/s output + $0.05/s input.
5. **Cancel** is `DELETE /v2/video_generation/{task_id}` and only works for `queued` tasks (`running` returns an error). `cancel_job` reports this. fal jobs are cancelled via their `cancel_url`.
6. **fal client:** plain HTTP against `queue.fal.run` for submit/poll (easier to mock); `fal-client` is used only for `upload_file`, with a data-URI fallback for images up to 8 MB.
7. **`mcp` is pinned `<2`.** mcp 2.x renamed `FastMCP` to `MCPServer`; the spec asks for FastMCP.
8. **MiniMax-H3 480P price** ($0.038/s, served by RunningHub, "H3-RH" row) was missing from the spec's table; added. Flagship image price: the first few images per task are free, the estimator ignores that (conservative).
9. **Distilled LongCat is `speed="fast"`**: `fal-ai/longcat-video/distilled/{text,image}-to-video/{480p,720p}` at $0.005/s (480p, 15 fps) and $0.01/s (720p, 30 fps).
10. **480p LongCat output fps.** The 480p endpoints default to `fps=15` and bill at 15 fps; the server sets `fps` to the billing fps and `num_frames = round(duration_s * billing_fps)` (clamped 17-961) so the clip lasts `duration_s` and the bill matches.
11. **Image-to-video fal endpoints take no `aspect_ratio`** (the image decides) and `prompt` is optional there.
12. **Budget accounting** also counts submitted-but-unbilled jobs (last 3 days) at their estimate. This goes beyond the spec so parallel submits can't exceed the budget.
13. **H3 models:** the API also lists `-Max`, `-Max-Turbo`, `-MG`, `-NC`; out of scope (spec §11), the validator only accepts the three flagship models.

## Verified facts (2026-11-25)

- fal LongCat 720p: $0.04 per generated second at 30 fps; 480p: $0.025 at 15 fps. `num_frames` 17-961 (default 162). Output `{video.url, seed, prompt}`.
- MiniMax create: `POST https://api.minimax.io/v2/video_generation` returns `{task_id}`; query `GET /v2/query/video_generation/{id}` returns `{task:{status, content.url, usage:{total_seconds,input_seconds,output_seconds,input_image_count,...}}}` (or the flat shape with `response_format=flat`); list `GET /v2/query/video_generation` takes `page_num`, `page_size`, `filter.status`, `filter.model`, `filter.task_ids`, `filter.task_type`, last 7 days.
- Errors: `{type:"error", error:{type,message,http_code}, request_id}`; 429/5xx retried, 402 = out of credit, 400/422 = validation.
- File upload: `POST /v1/files/upload` multipart with `purpose=video_generation_input`; returns `file.file_id` (integer) which is referenced as `mm_file://{file_id}` (valid 7 days).
- Limits (images 30 MB, video 50 MB, audio 15 MB, clips 2-15 s / 15 s total, 256-5760 px, ratio 0.4-2.5, 23.976-60 fps, body 64 MB) match the spec. Lite and NC reject `ratio=adaptive`. I2V ignores `ratio`.
- Output video URLs are time-limited: download immediately (done on completion; `check_job` re-polls for a fresh URL if a download failed).

## Not re-verified

The Claude Code plugin docs pages were not re-fetched, but `claude plugin validate ./video-studio` and `claude plugin validate .` (marketplace) both pass (2026-11-25). The only findings were public-directory extras (LICENSE, icon) and a missing marketplace description, none needed for a local install. The `/plugin marketplace add <path>` + `/plugin install video-studio@video-studio-local` flow itself has **not been run end to end**. Live API calls (`tests/smoke_live.py --live`) have not been run either: no keys were used while building.
