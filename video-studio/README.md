# video-studio (Claude Code plugin)

Generate and edit short videos from inside Claude Code with two providers:

- **fal.ai LongCat-Video**: cheap drafts and final vertical B-roll for Shorts/TikTok.
- **MiniMax H3**: edit your own cooking footage (reference-to-video), hero shots, native audio, 2K, consistent characters.

**No billing surprises:** every paid call shows its estimate first, anything above a threshold needs `confirm=true`, and a monthly budget is a hard stop.

## Prerequisites

1. [`uv`](https://docs.astral.sh/uv/) (runs the server; no global installs).
2. `ffmpeg` and `ffprobe` on PATH (probing, trimming, re-encoding). Windows: `scoop install ffmpeg` or `winget install ffmpeg`; macOS: `brew install ffmpeg`; Linux: your package manager.
3. API keys:
   - `FAL_KEY` from <https://fal.ai/dashboard/keys>
   - `MINIMAX_API_KEY` from <https://platform.minimax.io> (the account must use the **Pay-as-you-go** API for H3)

   Either key may be missing: the other provider still works, and the failing tool names the missing variable.

### Setting the environment variables

| OS | Command (then restart Claude Code) |
|---|---|
| Windows (PowerShell) | `[Environment]::SetEnvironmentVariable("FAL_KEY","...","User")` and the same for `MINIMAX_API_KEY` |
| macOS (zsh) | `echo 'export FAL_KEY=...' >> ~/.zshrc` and the same for `MINIMAX_API_KEY` |
| Linux (bash) | `echo 'export FAL_KEY=...' >> ~/.bashrc` and the same for `MINIMAX_API_KEY` |

Keys are only read from the environment. They are never written to files, logs or tool output.

## Install

The marketplace file is at the repository root (`.claude-plugin/marketplace.json`). In Claude Code:

```
/plugin marketplace add waqasxh/video-studio-4-claude
/plugin install video-studio@video-studio-local
```

To install from a local clone instead, pass the clone's folder path to `/plugin marketplace add`.

Then run `/mcp` and check that `video-studio` lists 8 tools.

## Quickstart (3 commands)

```
/short 3 B-roll shots of a sourdough loaf being sliced, for a baking tips Short
/cooking-edit D:\footage\plating.mp4 make the background a bright marble counter
/video-spend
```

## Tools

`estimate_cost` (free), `longcat_generate`, `h3_generate`, `h3_reference_edit`, `check_job`, `list_jobs`, `cancel_job`, `spend_report`.

Every paid tool takes `dry_run` (estimate only, nothing sent), `confirm` (needed above the threshold), `wait` and `timeout_s`. If a job outlives `timeout_s` you get a `job_id`; use `check_job` later.

Outputs: `<output_dir>/<YYYY-MM-DD>/<provider>_<slug>_<job_id>.mp4` with a `.json` sidecar (prompt, params, seed, estimated and actual cost, provider task id, source URLs). Trims/re-encodes go to `<output_dir>/.work/`; your source footage is never touched. State lives in `~/.video-studio/` (`jobs.jsonl`, `ledger.jsonl`, `config.toml`).

## Cost table (USD, verified 2026-11-25; see NOTES.md)

| Provider | Model / tier | Rate |
|---|---|---|
| fal | LongCat 480p (draft) | $0.025 / generated s (15 fps billing) |
| fal | LongCat 720p (final) | $0.04 / generated s (30 fps billing) |
| fal | LongCat distilled 480p / 720p (`speed=fast`) | $0.005 / $0.01 per s |
| MiniMax | H3 2K | $0.13 out + $0.13 in video per s, $0.04 / extra image |
| MiniMax | H3 768P | $0.08 / $0.08 per s, $0.04 / image |
| MiniMax | H3 480P | $0.038 / $0.038 per s, $0.04 / image |
| MiniMax | H3-Highspeed 768P / 480P | $0.06 / $0.04 per s (in = out), $0.03 / image |
| MiniMax | H3-Lite 768P / 480P | $0.04 / $0.025 per s (in = out), $0.02 / image |

Reference-edit cost = input video seconds + output seconds. Image estimates are conservative (MiniMax gives some images free per task).

## Configuration and budget

Copy `config.example.toml` to `~/.video-studio/config.toml` (Windows: `%USERPROFILE%\.video-studio\config.toml`):

```toml
confirm_above_usd = 0.50      # calls above this need confirm=true
monthly_budget_usd = 120.00   # hard stop; raise this number to change the budget
warn_at_budget_fraction = 0.8
output_dir = "./videos"
```

Submitted-but-unfinished jobs count toward the budget (at their estimate), so parallel jobs cannot overshoot it.

## Development

```
cd server
uv sync
uv run pytest -q ../tests                      # unit + mock tests, no network
uv run python ../tests/smoke_live.py --live    # spends ~$0.15 after a y/N prompt
```
