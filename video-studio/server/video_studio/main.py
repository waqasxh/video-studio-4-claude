"""FastMCP server: the 8 video-studio tools.

Implementation functions (`do_*`) take a Runtime so they can be tested without MCP or network.
Every paid tool: validate -> estimate -> (dry_run stops) -> budget/confirm gates -> key check -> API call.
"""

from __future__ import annotations

import asyncio
import functools
import math
import sys
from pathlib import Path
from typing import Any

from . import jobs, media, pricing
from .config import MissingKeyError, load_config
from .jobs import JobSpec, Runtime
from .ledger import Ledger
from .media import MediaError
from .pricing import ValidationError
from .providers import ProviderError
from .providers.fal_longcat import FalLongCat
from .providers.minimax_h3 import MiniMaxH3, build_content


def make_runtime() -> Runtime:
    cfg = load_config()
    return Runtime(
        cfg=cfg,
        ledger=Ledger(cfg.ledger_path),
        store=jobs.JobStore(cfg.jobs_path),
        provider_factories={"longcat": FalLongCat, "minimax": MiniMaxH3},
    )


def safe(fn):
    """Turn expected failures into structured, readable error responses."""

    @functools.wraps(fn)
    def wrapper(*a, **kw):
        try:
            return fn(*a, **kw)
        except MissingKeyError as exc:
            return {"ok": False, "error_type": "missing_key", "error": str(exc), "summary": str(exc)}
        except (ValidationError, MediaError) as exc:
            out = {"ok": False, "error_type": "validation", "error": str(exc), "summary": f"Not sent: {exc}"}
            if getattr(exc, "details", None):
                out["details"] = exc.details
            return out
        except ProviderError as exc:
            return {"ok": False, "error_type": exc.kind, "error": str(exc), "summary": f"Provider error: {exc}"}

    return wrapper


def _preflight(rt: Runtime, estimate: dict[str, Any], *, dry_run: bool, confirm: bool, extra: dict[str, Any]) -> dict[str, Any] | None:
    """Shared dry_run + gates. Returns a response to send back, or None to proceed."""
    usd = estimate["total_usd"]
    if dry_run:
        committed = rt.month_committed()
        blocked = pricing.apply_gates(
            usd, confirm=False, confirm_above_usd=rt.cfg.confirm_above_usd,
            monthly_budget_usd=rt.cfg.monthly_budget_usd, month_spent_usd=committed,
        )
        return {
            "ok": True, "dry_run": True, "estimate": estimate, "estimate_usd": usd,
            "would_need_confirmation": bool(blocked and blocked.get("needs_confirmation")),
            "would_exceed_budget": bool(blocked and blocked.get("refused")),
            "month_spent_usd": committed, "monthly_budget_usd": rt.cfg.monthly_budget_usd,
            **extra, "summary": f"Dry run: estimated ${usd:.2f}. Nothing was sent or charged.",
        }
    blocked = jobs.gate(rt, usd, confirm)
    if blocked:
        blocked.setdefault("ok", False)
        blocked["summary"] = blocked.get("reason") or blocked.get("message", "")
        return blocked
    return None


def _is_url(ref: str) -> bool:
    return media.is_remote(ref)


# ----------------------------------------------------------------------------- tools


@safe
def do_estimate_cost(rt: Runtime, provider: str, model: str | None, resolution: str | None, duration_s: float,
                     input_video_s: float, input_images: int) -> dict[str, Any]:
    est = pricing.estimate_cost(provider, model, resolution, duration_s, input_video_s, input_images)
    committed = rt.month_committed()
    return {
        "ok": True, "estimate": est, "estimate_usd": est["total_usd"],
        "month_spent_usd": committed, "monthly_budget_usd": rt.cfg.monthly_budget_usd,
        "needs_confirmation": est["total_usd"] > rt.cfg.confirm_above_usd,
        "summary": f"Estimated ${est['total_usd']:.2f} ({est['provider']}/{est['model']}). Free call, nothing charged.",
    }


@safe
def do_longcat_generate(rt: Runtime, prompt: str, image: str | None, quality: str, aspect_ratio: str | None,
                        duration_s: float | None, seed: int | None, negative_prompt: str | None, speed: str,
                        dry_run: bool, confirm: bool, wait: bool, timeout_s: int) -> dict[str, Any]:
    d = rt.cfg.defaults.get("short", {})
    aspect_ratio = aspect_ratio or d.get("aspect_ratio", "9:16")
    duration_s = duration_s or d.get("duration_s", 5)
    if quality not in ("draft", "final"):
        raise ValidationError("quality must be 'draft' (480p) or 'final' (720p)")
    if speed not in ("normal", "fast"):
        raise ValidationError("speed must be 'normal' or 'fast' (distilled)")
    if aspect_ratio not in pricing.FAL_ASPECTS:
        raise ValidationError(f"aspect_ratio must be one of {', '.join(pricing.FAL_ASPECTS)}")
    if duration_s <= 0:
        raise ValidationError("duration_s must be positive")
    if not image and not prompt.strip():
        raise ValidationError("prompt must not be empty")
    local_image: Path | None = None
    if image and not _is_url(image):
        local_image = Path(image).expanduser()
        if not local_image.is_file():
            raise ValidationError(f"image not found: {image}")

    res, rate, fps = pricing.FAL_TIERS[(quality, speed)]
    est = pricing.estimate_fal(quality, speed, duration_s)
    endpoint = pricing.fal_endpoint(quality, speed, image_to_video=bool(image))
    early = _preflight(rt, est, dry_run=dry_run, confirm=confirm, extra={"endpoint": endpoint})
    if early:
        return early

    def build(prov: FalLongCat) -> dict[str, Any]:
        body: dict[str, Any] = {"prompt": prompt, "num_frames": est["num_frames"], "fps": fps}
        if image:
            body["image_url"] = str(local_image and prov.upload_image(local_image) or image)
        else:
            body["aspect_ratio"] = aspect_ratio  # image-to-video: the image decides the ratio
        if negative_prompt:
            body["negative_prompt"] = negative_prompt
        if seed is not None:
            body["seed"] = seed
        return {"endpoint": endpoint, "input": body}

    spec = JobSpec(
        provider="longcat", model=est["model"], prompt=prompt or "image-to-video", estimate=est,
        public_params={
            "endpoint": endpoint, "quality": quality, "speed": speed, "aspect_ratio": aspect_ratio,
            "duration_s": duration_s, "num_frames": est["num_frames"], "seed": seed,
            "negative_prompt": negative_prompt, "image": image,
            "source_urls": {"image": image} if image and _is_url(image) else {},
        },
        build_submit=build, pricing_info={"rate_usd_per_s": rate, "billing_fps": fps},
    )
    return jobs.submit_job(rt, spec, wait=wait, timeout_s=timeout_s)


def _image_ref(prov: MiniMaxH3, ref: str, *, allow_upload: bool = True) -> str:
    """URL passthrough; local image -> base64 data URI (images are <= 30 MB each)."""
    if _is_url(ref):
        return ref
    return media.data_uri(Path(ref).expanduser())


@safe
def do_h3_generate(rt: Runtime, prompt: str, first_frame: str | None, last_frame: str | None, model: str | None,
                   resolution: str | None, duration_s: int, ratio: str | None, generate_audio: bool | None,
                   dry_run: bool, confirm: bool, wait: bool, timeout_s: int) -> dict[str, Any]:
    d = rt.cfg.defaults.get("cooking", {})
    model = model or d.get("model", "MiniMax-H3")
    resolution = (resolution or d.get("resolution", "768P")).upper()
    generate_audio = d.get("generate_audio", False) if generate_audio is None else generate_audio
    plan = pricing.validate_h3_request(
        prompt=prompt, model=model, resolution=resolution, duration_s=duration_s, ratio=ratio,
        first_frame=bool(first_frame), last_frame=bool(last_frame),
    )
    frames = [f for f in (first_frame, last_frame) if f]
    for f in frames:
        if not _is_url(f):
            p = Path(f).expanduser()
            media.check_image(media.probe_media(p, "image"))
    est = pricing.estimate_h3(model, resolution, plan.duration, 0, len(frames))
    early = _preflight(rt, est, dry_run=dry_run, confirm=confirm, extra={"mode": plan.mode})
    if early:
        return early

    def build(prov: MiniMaxH3) -> dict[str, Any]:
        content = build_content(
            prompt,
            first_frame=_image_ref(prov, first_frame) if first_frame else None,
            last_frame=_image_ref(prov, last_frame) if last_frame else None,
        )
        return {"body": {
            "model": model, "content": content, "resolution": resolution, "duration": plan.duration,
            "ratio": plan.ratio, "generate_audio": generate_audio,
        }}

    spec = JobSpec(
        provider="minimax", model=model, prompt=prompt, estimate=est,
        public_params={
            "mode": plan.mode, "model": model, "resolution": resolution, "duration_s": plan.duration,
            "ratio": plan.ratio, "generate_audio": generate_audio,
            "first_frame": first_frame, "last_frame": last_frame,
            "source_urls": {k: v for k, v in (("first_frame", first_frame), ("last_frame", last_frame)) if v and _is_url(v)},
        },
        build_submit=build, pricing_info={"model": model, "resolution": resolution},
    )
    return jobs.submit_job(rt, spec, wait=wait, timeout_s=timeout_s)


@safe
def do_h3_reference_edit(rt: Runtime, instruction: str, videos: list[str] | None, images: list[str] | None,
                         audio: list[str] | None, trim: list[dict[str, float] | None] | None, model: str | None,
                         resolution: str | None, duration_s: int | None, ratio: str | None,
                         generate_audio: bool | None, dry_run: bool, confirm: bool, wait: bool,
                         timeout_s: int) -> dict[str, Any]:
    d = rt.cfg.defaults.get("cooking", {})
    model = model or d.get("model", "MiniMax-H3")
    resolution = (resolution or d.get("resolution", "768P")).upper()
    generate_audio = d.get("generate_audio", False) if generate_audio is None else generate_audio
    videos, images, audio, trim = videos or [], images or [], audio or [], trim or []
    if not (videos or images or audio):
        raise ValidationError("h3_reference_edit needs at least one reference video, image or audio file")
    if len(trim) > len(videos):
        raise ValidationError("trim has more entries than videos")

    # --- inspect + plan (free, local; never touches the source files)
    plans: list[media.ClipPlan] = []
    for i, v in enumerate(videos):
        if _is_url(v):
            raise ValidationError("videos must be local files so their duration can be probed and billed accurately")
        t = (trim[i] if i < len(trim) else None) or {}
        info = media.probe_media(Path(v).expanduser(), "video")
        try:
            plans.append(media.plan_video(info, t.get("start_s"), t.get("end_s")))
        except MediaError as exc:
            exc.details = {"clip": info.to_dict(), "hint": "ask the user which part to keep, then pass trim"}
            raise
    input_video_s = media.check_reference_set(plans) if plans else 0.0
    for a in audio:
        if not _is_url(a):
            media.check_audio(media.probe_media(Path(a).expanduser(), "audio"))
    for im in images:
        if not _is_url(im):
            media.check_image(media.probe_media(Path(im).expanduser(), "image"))

    if duration_s is None:
        duration_s = min(15, max(4, round(input_video_s))) if input_video_s else 5
    plan = pricing.validate_h3_request(
        prompt=instruction, model=model, resolution=resolution, duration_s=duration_s, ratio=ratio,
        n_ref_images=len(images), n_ref_videos=len(videos), n_ref_audio=len(audio),
    )
    billed_in = math.ceil(input_video_s)  # usage reports whole seconds; estimate conservatively
    est = pricing.estimate_h3(model, resolution, plan.duration, billed_in, len(images))
    clips = [
        {**p.info.to_dict(), "use_seconds": round(p.effective_s, 2), "will_trim": p.trim,
         "will_reencode": p.reencode_reasons}
        for p in plans
    ]
    early = _preflight(rt, est, dry_run=dry_run, confirm=confirm, extra={"mode": "r2v", "clips": clips})
    if early:
        return early

    work_dir = rt.cfg.resolve_output_dir() / ".work"

    def build(prov: MiniMaxH3) -> dict[str, Any]:
        vpaths = [media.materialize_video(p, work_dir) for p in plans]  # trims/re-encodes go to .work/
        locals_: list[tuple[str, Path]] = [("v", p) for p in vpaths]
        locals_ += [("a", Path(a).expanduser()) for a in audio if not _is_url(a)]
        locals_ += [("i", Path(i).expanduser()) for i in images if not _is_url(i)]
        encoded = {id(p): media.b64_size(p) for _, p in locals_}
        total = sum(encoded.values())
        refs: dict[int, str] = {}
        for _, p in sorted(locals_, key=lambda kp: encoded[id(kp[1])], reverse=True):
            if total <= media.MAX_BODY_BYTES_B64:
                break  # remaining files fit inline as base64
            refs[id(p)] = prov.upload_file(p)  # big files go through MiniMax's file API
            total -= encoded[id(p)]

        def ref(p: Path) -> str:
            return refs.get(id(p)) or media.data_uri(p)

        content = build_content(
            instruction,
            ref_videos=[ref(p) for p in vpaths],
            ref_audio=[a if _is_url(a) else ref(Path(a).expanduser()) for a in audio],
            ref_images=[i if _is_url(i) else ref(Path(i).expanduser()) for i in images],
        )
        return {"body": {
            "model": model, "content": content, "resolution": resolution, "duration": plan.duration,
            "ratio": plan.ratio, "generate_audio": generate_audio,
        }}

    spec = JobSpec(
        provider="minimax", model=model, prompt=instruction, estimate=est,
        public_params={
            "mode": "r2v", "model": model, "resolution": resolution, "duration_s": plan.duration,
            "ratio": plan.ratio, "generate_audio": generate_audio, "videos": videos, "trim": trim,
            "images": images, "audio": audio, "input_video_seconds": billed_in,
            "source_urls": {f"image_{n}": u for n, u in enumerate(images) if _is_url(u)},
        },
        build_submit=build, pricing_info={"model": model, "resolution": resolution},
    )
    return jobs.submit_job(rt, spec, wait=wait, timeout_s=timeout_s)


@safe
def do_spend_report(rt: Runtime, month: str | None) -> dict[str, Any]:
    rep = rt.ledger.report(month)
    budget = rt.cfg.monthly_budget_usd
    frac = rep["total_usd"] / budget if budget else 0.0
    rep.update(ok=True, monthly_budget_usd=budget, budget_used_fraction=round(frac, 3),
               pending_unbilled_usd=rt.store.pending_estimate_usd())
    if frac >= rt.cfg.warn_at_budget_fraction:
        rep["warning"] = f"{frac:.0%} of the monthly budget is used."
    rep["summary"] = f"{rep['month']}: ${rep['total_usd']:.2f} of ${budget:.2f} ({frac:.0%}) over {rep['calls']} call(s)."
    return rep


# ----------------------------------------------------------------------------- MCP wiring


def build_server(rt: Runtime | None = None):
    from mcp.server.fastmcp import FastMCP

    rt = rt or make_runtime()
    mcp = FastMCP("video-studio")
    offload = asyncio.to_thread  # network/ffmpeg work happens off the event loop

    @mcp.tool()
    async def estimate_cost(provider: str, model: str | None = None, resolution: str | None = None,
                            duration_s: float = 5, input_video_s: float = 0, input_images: int = 0) -> dict:
        """Free. Estimate the USD cost of any planned call. provider: 'longcat' (resolution 480p|720p; model 'distilled' for the cheap variant) or 'minimax' (model MiniMax-H3|-Highspeed|-Lite, resolution 480P|768P|2K)."""
        return await offload(do_estimate_cost, rt, provider, model, resolution, duration_s, input_video_s, input_images)

    @mcp.tool()
    async def longcat_generate(prompt: str, image: str | None = None, quality: str = "draft",
                               aspect_ratio: str | None = None, duration_s: float | None = None,
                               seed: int | None = None, negative_prompt: str | None = None, speed: str = "normal",
                               dry_run: bool = False, confirm: bool = False, wait: bool = True,
                               timeout_s: int = 300) -> dict:
        """LongCat-Video via fal.ai. Text-to-video, or image-to-video when `image` (local path or URL) is given. quality: draft=480p (~$0.025/s) | final=720p (~$0.04/s). speed=fast uses the cheaper distilled model. Shows cost first: use dry_run=true, and confirm=true only after the user agrees to a cost above the threshold."""
        return await offload(do_longcat_generate, rt, prompt, image, quality, aspect_ratio, duration_s, seed,
                         negative_prompt, speed, dry_run, confirm, wait, timeout_s)

    @mcp.tool()
    async def h3_generate(prompt: str, first_frame: str | None = None, last_frame: str | None = None,
                          model: str | None = None, resolution: str | None = None, duration_s: int = 5,
                          ratio: str | None = "9:16", generate_audio: bool | None = None,
                          dry_run: bool = False, confirm: bool = False, wait: bool = True,
                          timeout_s: int = 300) -> dict:
        """MiniMax H3 text-to-video, or image-to-video with first_frame / last_frame (local path or URL; last_frame needs first_frame). duration_s 4-15. generate_audio=true for native sound (default from config, false)."""
        return await offload(do_h3_generate, rt, prompt, first_frame, last_frame, model, resolution, duration_s,
                         ratio, generate_audio, dry_run, confirm, wait, timeout_s)

    @mcp.tool()
    async def h3_reference_edit(instruction: str, videos: list[str] | None = None, images: list[str] | None = None,
                                audio: list[str] | None = None, trim: list[dict[str, float] | None] | None = None,
                                model: str | None = None, resolution: str | None = None,
                                duration_s: int | None = None, ratio: str | None = None,
                                generate_audio: bool | None = None, dry_run: bool = False, confirm: bool = False,
                                wait: bool = True, timeout_s: int = 300) -> dict:
        """MiniMax H3 reference-to-video: rework the user's own footage or keep a character/product consistent. videos: up to 3 local clips (2-15s each, 15s total); images: up to 9; audio: up to 3. trim: per-video {start_s, end_s} (same order as videos). Cost = input + output seconds. Source files are never modified."""
        return await offload(do_h3_reference_edit, rt, instruction, videos, images, audio, trim, model, resolution,
                         duration_s, ratio, generate_audio, dry_run, confirm, wait, timeout_s)

    @mcp.tool()
    async def check_job(job_id: str) -> dict:
        """Poll one job once; downloads the video and writes sidecar + ledger if it has finished."""
        return await offload(safe(jobs.check_job), rt, job_id)

    @mcp.tool()
    async def list_jobs(limit: int = 10, status: str | None = None, remote: bool = False) -> dict:
        """Recent jobs from the local job store. remote=true also lists MiniMax's own last-7-days task list."""
        return await offload(safe(jobs.list_jobs), rt, limit, status, remote)

    @mcp.tool()
    async def cancel_job(job_id: str) -> dict:
        """Cancel a job. MiniMax can only cancel queued tasks (not running ones)."""
        return await offload(safe(jobs.cancel_job), rt, job_id)

    @mcp.tool()
    async def spend_report(month: str | None = None) -> dict:
        """Spend by provider, model and day for a month (YYYY-MM, default current) versus the monthly budget."""
        return await offload(do_spend_report, rt, month)

    return mcp


def run() -> None:
    try:
        media.check_tools()
    except MediaError as exc:  # don't crash: tools that need ffmpeg report this clearly
        print(f"[video-studio] WARNING: {exc}", file=sys.stderr)
    build_server().run()


if __name__ == "__main__":
    run()
