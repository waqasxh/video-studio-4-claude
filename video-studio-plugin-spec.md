# Build spec: `video-studio` Claude Code plugin (LongCat-Video + MiniMax H3)

> **For Claude Code:** You are building this plugin from scratch. Follow this spec. Where the spec quotes API details, **re-verify them against the live docs linked in §9 before you write the client code**, because these APIs change often. If a detail in the live docs contradicts this spec, follow the docs and add a note to `NOTES.md`.

---

## 1. Goal

A Claude Code plugin that lets me generate and edit short videos from inside Claude Code, using two providers:

| Provider | Model | Used for |
|---|---|---|
| **fal.ai** | LongCat-Video (Meituan, open weights, hosted by fal) | Cheap drafts and final B-roll for short informational videos (YouTube Shorts / TikTok) |
| **MiniMax** (official API) | MiniMax H3 family | Editing my own cooking footage (reference-to-video), hero shots, and clips that need native audio, 2K, or a consistent character |

My use cases:
1. **Informational shorts** for YouTube Shorts and TikTok. Mostly vertical 9:16 B-roll that I'll cover with a voiceover. 720p is fine.
2. **Cooking videos** for YouTube. I film them myself and edit them. H3 is used on *selected shots* (intro, transitions, plating/hero shots, background fixes), not whole videos.

**Most important rule: no billing surprises.** Every paid call shows its estimated cost first, and anything above a threshold needs explicit confirmation.

---

## 2. Tech choices

- **Language:** Python 3.11+, run with `uv` (no global installs). Use the official MCP Python SDK (`mcp`, with `FastMCP`) and `httpx` for HTTP.
- **fal client:** use the `fal-client` package (it handles queue submit/poll and file upload). If it's awkward, plain HTTP against fal's queue API is fine.
- **Media tools:** `ffmpeg`/`ffprobe` on PATH, used to probe durations, trim clips, and re-encode to H.264/AAC. Check for them at startup and return a clear error if they're missing.
- **Secrets:** read from env vars `FAL_KEY` and `MINIMAX_API_KEY`. Never write them to files, logs, or tool outputs.
- **Platform:** must work on Windows, macOS, and Linux. Use `pathlib` everywhere and don't rely on shell-specific commands.

---

## 3. Plugin layout

Check the current Claude Code plugin docs for the exact manifest schema before you write these files.

```
video-studio/
├── .claude-plugin/
│   └── plugin.json            # name, version, description, author
├── .mcp.json                  # registers the MCP server (see below)
├── skills/
│   └── video-studio/
│       └── SKILL.md           # routing + cost rules for Claude (see §7)
├── commands/
│   ├── short.md               # /short  – make a vertical B-roll clip for a short
│   ├── cooking-edit.md        # /cooking-edit – edit one of my cooking clips with H3
│   └── video-spend.md         # /video-spend – show spend this month
├── server/
│   ├── pyproject.toml
│   └── video_studio/
│       ├── __init__.py
│       ├── main.py            # FastMCP server + tool definitions
│       ├── config.py          # loads config.toml + env
│       ├── pricing.py         # price tables + estimators (single source of truth)
│       ├── ledger.py          # spend ledger (JSONL)
│       ├── media.py           # ffprobe/ffmpeg helpers, upload helpers
│       ├── providers/
│       │   ├── fal_longcat.py
│       │   └── minimax_h3.py
│       └── jobs.py            # job store: submit, poll, download
├── config.example.toml
├── tests/
├── README.md
└── NOTES.md                   # deviations from this spec, verified API facts + date checked
```

Also create a local marketplace file so I can install the plugin from disk. Put `.claude-plugin/marketplace.json` in the parent folder and list `video-studio` in it. Then add install steps to the README: `/plugin marketplace add <path>` followed by `/plugin install video-studio@<marketplace>`. Verify these commands against the current docs.

`.mcp.json` should launch the server with `uv`, for example:

```json
{
  "mcpServers": {
    "video-studio": {
      "command": "uv",
      "args": ["run", "--directory", "${CLAUDE_PLUGIN_ROOT}/server", "video-studio-mcp"],
      "env": {
        "FAL_KEY": "${FAL_KEY}",
        "MINIMAX_API_KEY": "${MINIMAX_API_KEY}"
      }
    }
  }
}
```

---

## 4. Configuration (`config.toml`, with defaults)

Look for the config file in `~/.video-studio/config.toml`; if it isn't there, use built-in defaults.

```toml
output_dir = "./videos"              # relative to the current project
confirm_above_usd = 0.50             # any single call above this needs confirm=true
monthly_budget_usd = 120.00          # hard stop when the ledger would exceed this
warn_at_budget_fraction = 0.8

[defaults.short]                     # informational shorts
provider = "longcat"
aspect_ratio = "9:16"
duration_s = 5

[defaults.cooking]
provider = "minimax"
model = "MiniMax-H3"
resolution = "768P"
generate_audio = false               # I add my own audio in the edit
```

---

## 5. Provider details (verify against docs in §9)

### 5.1 fal.ai – LongCat-Video

Endpoint IDs (each has docs at `https://fal.ai/models/<endpoint-id>/llms.txt`):

| Endpoint ID | Use |
|---|---|
| `fal-ai/longcat-video/text-to-video/480p` | drafts |
| `fal-ai/longcat-video/text-to-video/720p` | finals |
| `fal-ai/longcat-video/image-to-video/480p` | drafts from an image |
| `fal-ai/longcat-video/image-to-video/720p` | finals from an image |
| `fal-ai/longcat-video/distilled/...` | faster variants; check their pricing and offer them as `speed="fast"` if they're cheaper or faster |

Key inputs for the 720p text-to-video endpoint (from its docs):
- `prompt` (required)
- `negative_prompt`
- `num_frames` (17–961, default 162)
- `num_inference_steps` (8–50, default 40)
- `guidance_scale` (1–10, default 4)
- `aspect_ratio` (`16:9` | `9:16` | `1:1`)
- `fps` (default 30)
- `seed`
- `enable_prompt_expansion`
- `video_output_type`, `video_quality`
- `acceleration`

The image-to-video endpoints also take `image_url`.

Output: `video.url`, `seed`, `prompt`.

**Pricing:**
- 720p: $0.04 per generated second, counted at 30 fps
- 480p: $0.025 per generated second, counted at 15 fps

So `billed_seconds = num_frames / billing_fps`. The tool takes `duration_s`, and you convert it with `num_frames = round(duration_s * billing_fps)`, clamped to the allowed range. Example: 162 frames at 30 fps = 5.4 s ≈ $0.22.

**Local images:** upload them with fal's storage upload (`fal_client.upload_file`) and pass the returned URL.

### 5.2 MiniMax – H3 (Video Generation V2, async)

- Base URL: `https://api.minimax.io`, with header `Authorization: Bearer $MINIMAX_API_KEY`.
- The account must use the **Pay-as-you-go** API for H3.
- **Create:** `POST /v2/video_generation` returns `task_id`.
- **Query:** `GET /v2/query/video_generation/{task_id}` returns `task.status`, one of `queued | running | succeeded | failed | cancelled`. On success:
  - the video is at `task.content.url`
  - actual usage is in `task.usage`: `total_seconds`, `input_seconds`, `output_seconds`, `input_image_count`
- **List:** `GET /v2/query/video_generation` covers the last 7 days.
- **Cancel:** check the docs for a DELETE endpoint. If it exists, expose it.
- **Errors:** the body is shaped like `{error: {type, message, http_code}, request_id}`. Treat 429 and 5xx as retryable with backoff, 402 as "out of credit", and 400 or 422 as a validation error. For validation errors, show the message to the user.

**Request body:**

```json
{
  "model": "MiniMax-H3",
  "content": [
    {"type": "text", "text": "<instruction, max 7000 chars>"},
    {"type": "image_url", "image_url": {"url": "..."}, "role": "first_frame"},
    {"type": "image_url", "image_url": {"url": "..."}, "role": "last_frame"}
  ],
  "resolution": "768P",
  "duration": 5,
  "ratio": "9:16",
  "generate_audio": false
}
```

**Content roles:**
- `first_frame` and `last_frame` are for image-to-video. A `last_frame` must be paired with a `first_frame`.
- `reference_image` (up to 9), `reference_video` (up to 3 clips) and `reference_audio` (up to 3) are for reference-to-video.
- **Image-to-video and reference-to-video cannot be mixed in one request.**

**Ratio rules:**
- Text-to-video: `ratio` is required and cannot be `adaptive`.
- Image-to-video: the input image sets the ratio.
- Reference-to-video: `ratio` defaults to `adaptive`.

**Models:**

| Model | Resolutions | Duration |
|---|---|---|
| `MiniMax-H3` | 480P, 768P, 2K | 4–15 s |
| `MiniMax-H3-Highspeed` | 480P, 768P | 4–15 s |
| `MiniMax-H3-Lite` | 480P, 768P | 4–15 s |

Lite does not support `adaptive` ratio. Validate model + resolution + duration + ratio locally before you send anything.

**Media passing:** a URL can be:
- a public URL
- `mm_file://{file_id}`
- a base64 data URI

The whole request body must be 64 MB or less. For local videos:
- Use base64 only if the encoded body stays under about 60 MB.
- Otherwise use MiniMax's file upload API (find it in the docs index) and send `mm_file://`.

**Reference video limits:**
- MP4 or MOV, H.264 or H.265 video, AAC or MP3 audio
- 50 MB or less per clip, up to 3 clips
- each clip 2–15 s, **15 s or less in total**
- 23.976–60 fps
- sides 256–5760 px, aspect ratio 0.4–2.5

**Before upload, run each clip through ffprobe.** If a clip is too long, offer to trim it (with `start_s`/`end_s`). If a clip has the wrong codec or is too big, re-encode it with ffmpeg to H.264/AAC.

**Image limits:**
- JPG, PNG, WEBP or HEIC
- 30 MB or less
- sides 256–5760 px, aspect ratio 0.4–2.5

**Pricing (USD per second, flagship pay-as-you-go):**

| Model | Res | Output video | Input video | Extra input image (each) |
|---|---|---|---|---|
| MiniMax-H3 | 2K | 0.13 | 0.13 | 0.04 |
| MiniMax-H3 | 768P | 0.08 | 0.08 | 0.04 |
| MiniMax-H3-Highspeed | 768P | 0.06 | 0.06 | 0.03 |
| MiniMax-H3-Highspeed | 480P | 0.04 | 0.04 | 0.03 |
| MiniMax-H3-Lite | 768P | 0.04 | 0.04 | 0.02 |
| MiniMax-H3-Lite | 480P | 0.025 | 0.025 | 0.02 |

Input video is billed by its duration at the selected output resolution's rate.

**Upscaling:** there's also `MiniMax-H3-Regeneration`, which upscales 768P to 2K at $0.05/s for output plus $0.05/s for input, charged separately from the original task. Expose it as the `h3_upscale` tool only if the docs show a clear endpoint for it.

---

## 6. MCP tools

All tools return structured JSON plus a one-line human summary.

Every paid tool:
- accepts `dry_run: bool = false` and `confirm: bool = false`
- always runs the cost estimator first
- if `dry_run`, returns the estimate and stops
- if the estimate is above `confirm_above_usd` and `confirm` is false, returns `{"needs_confirmation": true, "estimate_usd": ...}` and does not call the API
- refuses (with a clear message) if the month's ledger plus the estimate would exceed `monthly_budget_usd`

Video generation takes minutes, so generation tools take `wait: bool = true` and `timeout_s: int = 300`:
- They poll with backoff (5 s rising to 20 s).
- If the job finishes in time, they download the video and return the local path.
- Otherwise they return `job_id` and `status="running"`, and Claude uses `check_job` later.
- MCP calls must never block past the timeout.

| Tool | Purpose | Key params |
|---|---|---|
| `estimate_cost` | Free. Estimate any planned call. | `provider`, `model`, `resolution`, `duration_s`, `input_video_s=0`, `input_images=0` |
| `longcat_generate` | LongCat text-to-video or image-to-video | `prompt`, `image` (local path or URL, optional; switches to image-to-video), `quality` (`draft`=480p \| `final`=720p), `aspect_ratio` (`9:16` default), `duration_s` (default 5), `seed`, `negative_prompt`, `speed` (`normal` \| `fast`=distilled), `dry_run`, `confirm`, `wait`, `timeout_s` |
| `h3_generate` | H3 text-to-video, or image-to-video with first/last frame | `prompt`, `first_frame`, `last_frame` (optional), `model` (`MiniMax-H3` \| `-Highspeed` \| `-Lite`), `resolution`, `duration_s` (4–15), `ratio`, `generate_audio`, plus the common params |
| `h3_reference_edit` | **Cooking edits.** Rework my own footage or keep a character/product consistent. | `instruction`, `videos` (list of local paths, up to 3, 15 s total), `images` (reference images, up to 9), `audio` (up to 3), `trim` (optional per-clip `start_s`/`end_s`), `model`, `resolution`, `duration_s`, `ratio`, `generate_audio`, plus the common params. Estimate **input + output** seconds. |
| `check_job` | Poll one job, and download the result if it's done | `job_id` |
| `list_jobs` | Recent jobs from the local job store (and optionally the MiniMax list endpoint) | `limit`, `status` |
| `cancel_job` | Cancel a running MiniMax job, if the API supports it | `job_id` |
| `spend_report` | Spend by provider, model and day for the current month vs. budget | `month` (optional, `YYYY-MM`) |

Rules for tools that touch files:
- **Output files** are saved to `<output_dir>/<YYYY-MM-DD>/<provider>_<short-slug>_<job_id>.mp4`, with a matching `.json` sidecar. The sidecar holds the prompt, all params, seed, the estimated cost, the actual cost (from usage when available), the provider task ID, and the source URLs.
- **Job store:** `~/.video-studio/jobs.jsonl`, append-only.
- **Ledger:** `~/.video-studio/ledger.jsonl`, one line per finished paid call: timestamp, provider, model, estimated USD, actual USD, job ID.
  - For MiniMax, compute the actual cost from `task.usage` using the price table.
  - For fal, compute it from the returned video's duration (probe it with ffprobe) at the billing fps.
- **Never** overwrite or delete my source footage. Trims and re-encodes go to a temp folder inside `output_dir/.work/`.

---

## 7. `skills/video-studio/SKILL.md` (content to include)

Write a skill that teaches Claude to:

1. **Route jobs to the right model:**
   - **Prompt exploration:** `longcat_generate quality=draft` (480p, about $0.025/s).
   - **Final B-roll for Shorts/TikTok:** `longcat_generate quality=final aspect_ratio=9:16` (720p, about $0.04/s).
   - **A shot needs a consistent character, mascot or product across clips:** `h3_reference_edit` with reference images.
   - **Editing my cooking footage** (restyle, extend, fix background, hero/plating shot): `h3_reference_edit` at 768P, and use 2K only if I ask.
   - **A shot needs generated sound:** `h3_generate generate_audio=true`.
   - **Cheaper H3 for tests:** `MiniMax-H3-Lite` (768P at $0.04/s).
2. **Show the estimate first:** always call `estimate_cost` (or `dry_run`) and show me the number before the first paid call in a session, and before any call above the threshold.
3. **Draft before final:** suggest 1–2 drafts at 480p before rendering at 720p or 2K.
4. **Prepare cooking clips:** ask which part of a clip to use when it's longer than 15 s, rather than trimming arbitrarily.
5. **Write good prompts:** subject, action, camera movement, lighting, style. Keep them short and concrete. For food, mention texture, steam, and close-up framing.
6. **Remind me about platform rules:** YouTube and TikTok require AI-content disclosure for realistic synthetic footage. Mention it once when a final clip is delivered.

---

## 8. Slash commands

- `/short <topic or shot description>`: propose 3 B-roll shot prompts for a short, estimate their cost, render drafts on approval, then render finals on approval.
- `/cooking-edit <path to clip> <what to change>`: probe the clip, propose a trim if needed, show the estimate (input + output seconds), then run `h3_reference_edit` on confirmation.
- `/video-spend`: run `spend_report` and summarize it in 3 lines.

---

## 9. Docs to verify against (fetch these before coding)

- fal LongCat endpoints: `https://fal.ai/models/fal-ai/longcat-video/text-to-video/720p/llms.txt` (and the same pattern for the other endpoint IDs in §5.1)
- MiniMax pricing: `https://platform.minimax.io/docs/guides/pricing-paygo.md`
- MiniMax V2 create: `https://platform.minimax.io/docs/api-reference/video-generation-v2-create.md`
- MiniMax V2 query: `https://platform.minimax.io/docs/api-reference/video-generation-v2-query.md`
- MiniMax V2 list: `https://platform.minimax.io/docs/api-reference/video-generation-v2-list.md`
- MiniMax docs index, for the file upload API, cancel, and regeneration: `https://platform.minimax.io/docs/llms.txt`
- Claude Code plugin, MCP and marketplace docs: current official docs

Record in `NOTES.md` the date you checked each doc and any differences from this spec.

---

## 10. Tests and acceptance

**Unit tests (no network):**
- pricing estimators for every model/resolution row
- frames↔seconds conversion
- validation rules (ratio, duration and resolution per model; mixing image-to-video with reference inputs; reference video limits)
- the confirmation and budget gates
- ledger aggregation

**Mock tests:**
- provider clients against recorded and faked HTTP responses, covering success, failure, 429 retry and timeout → job_id

**Live smoke test:**
- a script `tests/smoke_live.py` that only runs when I pass `--live`
- it runs one LongCat 480p, 2-second text-to-video job (about $0.05) and one `MiniMax-H3-Lite` 480P, 4-second text-to-video job (about $0.10), after printing the total and asking y/N

**Acceptance checklist:**
- [ ] `/plugin install` works from the local marketplace and the 8 tools show up in `/mcp`.
- [ ] A missing `FAL_KEY` or `MINIMAX_API_KEY` gives a clear message naming the env var, and the other provider still works.
- [ ] `dry_run` never calls a paid endpoint (verified by test).
- [ ] A call above `confirm_above_usd` without `confirm=true` never calls a paid endpoint.
- [ ] Jobs longer than `timeout_s` return a `job_id`, and `check_job` finishes them later.
- [ ] A cooking clip longer than 15 s or over 50 MB is caught before upload, with a trim or re-encode offered.
- [ ] Every finished job writes an mp4, a sidecar JSON and a ledger line, and `spend_report` totals match the ledger.
- [ ] README covers: prerequisites (uv, ffmpeg, keys), how to set the env vars on Windows/macOS/Linux, install, a 3-command quickstart, the cost table, and how to change the budget.

---

## 11. Out of scope for v1 (keep the code ready to add them later)

- A self-hosted LongCat backend. Put the provider behind an interface so a `longcat_local` provider (for example via LocalAI or a GPU server URL) can be added by changing config.
- Other H3 routes, such as fal's `MiniMax-H3-Max`, or resellers.
- Voiceover/TTS and automatic assembly of full shorts.
