---
name: video-studio
description: Generate and edit short videos with LongCat-Video (fal.ai) and MiniMax H3. Use when the user wants B-roll for YouTube Shorts/TikTok, a video draft, or to edit/extend/restyle their own cooking footage. Enforces cost estimates before every paid call.
---

# video-studio

Tools (MCP server `video-studio`): `estimate_cost`, `longcat_generate`, `h3_generate`, `h3_reference_edit`, `check_job`, `list_jobs`, `cancel_job`, `spend_report`.

## 1. Route the job to the right model

| Need | Call |
|---|---|
| Prompt exploration / drafts | `longcat_generate quality=draft` (480p, ~$0.025/s) |
| Final B-roll for Shorts/TikTok | `longcat_generate quality=final aspect_ratio=9:16` (720p, ~$0.04/s) |
| Cheapest possible test | add `speed=fast` (distilled: ~$0.005/s at 480p, ~$0.01/s at 720p) |
| A character, mascot or product must stay consistent across clips | `h3_reference_edit` with reference `images` |
| Edit the user's cooking footage (restyle, extend, fix background, hero/plating shot) | `h3_reference_edit` at `resolution=768P`; use `2K` only if the user asks |
| A shot needs generated sound | `h3_generate generate_audio=true` |
| Cheaper H3 for tests | `model=MiniMax-H3-Lite` (768P at $0.04/s, 480P at $0.025/s) |

## 2. Show the estimate first

- Before the **first paid call in a session**, and before any call above the confirm threshold, call `estimate_cost` (or the tool with `dry_run=true`) and show the user the number.
- If a tool returns `needs_confirmation`, show the estimate and ask. Re-call with `confirm=true` **only after the user agrees**. Never set `confirm=true` on your own.
- If a tool returns `refused` (monthly budget), tell the user; do not work around it.
- `h3_reference_edit` costs **input seconds + output seconds**, plus a fee per reference image.

## 3. Draft before final

Suggest 1-2 drafts at 480p (`quality=draft`) before rendering at 720p or 2K. Reuse the `seed` from a good draft for the final.

## 4. Prepare cooking clips

- Reference clips must be 2-15 s each, 15 s total, MP4/MOV, 50 MB or less. The tool probes them and re-encodes wrong codecs or oversized files into `<output_dir>/.work/`. Source footage is never modified.
- If a clip is longer than 15 s, **ask the user which part to use**, then pass `trim=[{"start_s": .., "end_s": ..}]`. Never trim arbitrarily.

## 5. Write good prompts

Subject, action, camera movement, lighting, style. Short and concrete. For food: texture, steam, glisten, close-up/macro framing, soft window light. Example: "Macro close-up of steam rising from a bowl of ramen, chopsticks lifting noodles, shallow depth of field, warm side light, slow push-in."

## 6. Long jobs

Generation takes minutes. Tools wait up to `timeout_s` (default 300); if the job isn't done they return `job_id` with `status="running"`. Call `check_job` later. Use `list_jobs` to find recent jobs. MiniMax can cancel **queued** tasks only.

## 7. Platform rules

When a final clip is delivered, remind the user once: YouTube and TikTok require disclosing AI-generated content when footage looks realistic.
