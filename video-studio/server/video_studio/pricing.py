"""Price tables, estimators and local request validation (single source of truth).

Prices verified against the live provider docs on 2026-11-25 (see NOTES.md).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

# --------------------------------------------------------------------------- fal / LongCat

# (quality, speed) -> (endpoint family suffix, usd per generated second, billing fps)
FAL_TIERS: dict[tuple[str, str], tuple[str, float, int]] = {
    ("draft", "normal"): ("480p", 0.025, 15),
    ("final", "normal"): ("720p", 0.04, 30),
    ("draft", "fast"): ("480p", 0.005, 15),  # distilled
    ("final", "fast"): ("720p", 0.01, 30),  # distilled
}
FAL_MIN_FRAMES = 17
FAL_MAX_FRAMES = 961
FAL_ASPECTS = ("16:9", "9:16", "1:1")


def fal_endpoint(quality: str, speed: str, image_to_video: bool) -> str:
    res, _, _ = FAL_TIERS[(quality, speed)]
    kind = "image-to-video" if image_to_video else "text-to-video"
    base = "fal-ai/longcat-video"
    if speed == "fast":
        base += "/distilled"
    return f"{base}/{kind}/{res}"


def fal_num_frames(duration_s: float, billing_fps: int) -> int:
    """duration -> frames, clamped to the endpoint's allowed range."""
    return max(FAL_MIN_FRAMES, min(FAL_MAX_FRAMES, round(duration_s * billing_fps)))


def fal_billed_seconds(num_frames: int, billing_fps: int) -> float:
    return num_frames / billing_fps


def estimate_fal(quality: str, speed: str, duration_s: float) -> dict[str, Any]:
    if (quality, speed) not in FAL_TIERS:
        raise ValueError(f"unknown LongCat tier quality={quality!r} speed={speed!r}")
    res, rate, fps = FAL_TIERS[(quality, speed)]
    frames = fal_num_frames(duration_s, fps)
    secs = fal_billed_seconds(frames, fps)
    return {
        "provider": "longcat",
        "model": f"longcat-{res}" + ("-distilled" if speed == "fast" else ""),
        "num_frames": frames,
        "billed_seconds": round(secs, 3),
        "rate_usd_per_s": rate,
        "total_usd": round(secs * rate, 4),
    }


# --------------------------------------------------------------------------- MiniMax H3

# (model, resolution) -> (output $/s, input video $/s, extra input image $ each)
H3_PRICES: dict[tuple[str, str], tuple[float, float, float]] = {
    ("MiniMax-H3", "2K"): (0.13, 0.13, 0.04),
    ("MiniMax-H3", "768P"): (0.08, 0.08, 0.04),
    # 480P for MiniMax-H3 is served by RunningHub ("H3-RH" row in the pricing page).
    ("MiniMax-H3", "480P"): (0.038, 0.038, 0.04),
    ("MiniMax-H3-Highspeed", "768P"): (0.06, 0.06, 0.03),
    ("MiniMax-H3-Highspeed", "480P"): (0.04, 0.04, 0.03),
    ("MiniMax-H3-Lite", "768P"): (0.04, 0.04, 0.02),
    ("MiniMax-H3-Lite", "480P"): (0.025, 0.025, 0.02),
}
H3_MODELS = ("MiniMax-H3", "MiniMax-H3-Highspeed", "MiniMax-H3-Lite")
H3_RATIOS = ("21:9", "16:9", "4:3", "1:1", "3:4", "9:16")
H3_MIN_DURATION, H3_MAX_DURATION = 4, 15
H3_MAX_PROMPT_CHARS = 7000
H3_MAX_REF_IMAGES, H3_MAX_REF_VIDEOS, H3_MAX_REF_AUDIO = 9, 3, 3
H3_MAX_REF_SECONDS = 15


def h3_rates(model: str, resolution: str) -> tuple[float, float, float]:
    try:
        return H3_PRICES[(model, resolution)]
    except KeyError:
        raise ValueError(f"{model} does not support resolution {resolution}") from None


def estimate_h3(
    model: str,
    resolution: str,
    duration_s: float,
    input_video_s: float = 0,
    input_images: int = 0,
) -> dict[str, Any]:
    out_rate, in_rate, img_rate = h3_rates(model, resolution)
    out_cost = duration_s * out_rate
    in_cost = input_video_s * in_rate
    img_cost = input_images * img_rate  # conservative: ignores any per-task free-image quota
    return {
        "provider": "minimax",
        "model": model,
        "resolution": resolution,
        "output_seconds": duration_s,
        "input_video_seconds": input_video_s,
        "input_images": input_images,
        "output_usd": round(out_cost, 4),
        "input_video_usd": round(in_cost, 4),
        "input_images_usd": round(img_cost, 4),
        "total_usd": round(out_cost + in_cost + img_cost, 4),
    }


def h3_actual_cost(model: str, resolution: str, usage: dict[str, Any]) -> float:
    """Actual cost from task.usage using the price table."""
    out_rate, in_rate, img_rate = h3_rates(model, resolution)
    return round(
        usage.get("output_seconds", 0) * out_rate
        + usage.get("input_seconds", 0) * in_rate
        + usage.get("input_image_count", 0) * img_rate,
        4,
    )


def estimate_cost(
    provider: str,
    model: str | None = None,
    resolution: str | None = None,
    duration_s: float = 5,
    input_video_s: float = 0,
    input_images: int = 0,
) -> dict[str, Any]:
    """Free, generic estimator behind the `estimate_cost` tool."""
    provider = provider.lower()
    if provider in ("longcat", "fal"):
        res = (resolution or "720p").lower()
        quality = {"480p": "draft", "720p": "final"}.get(res)
        if quality is None:
            raise ValueError("LongCat resolution must be 480p or 720p")
        speed = "fast" if model and "distilled" in model.lower() else "normal"
        return estimate_fal(quality, speed, duration_s)
    if provider in ("minimax", "h3"):
        return estimate_h3(model or "MiniMax-H3", (resolution or "768P").upper(), duration_s, input_video_s, input_images)
    raise ValueError(f"unknown provider {provider!r} (use 'longcat' or 'minimax')")


# --------------------------------------------------------------------------- H3 request validation


class ValidationError(ValueError):
    pass


@dataclass
class H3Plan:
    mode: str  # t2v | i2v | r2v
    model: str
    resolution: str
    duration: int
    ratio: str


def validate_h3_request(
    *,
    prompt: str,
    model: str,
    resolution: str,
    duration_s: int | float,
    ratio: str | None,
    first_frame: bool = False,
    last_frame: bool = False,
    n_ref_images: int = 0,
    n_ref_videos: int = 0,
    n_ref_audio: int = 0,
) -> H3Plan:
    """Validate model + resolution + duration + ratio + content combination locally."""
    if not prompt or not prompt.strip():
        raise ValidationError("prompt/instruction must not be empty")
    if len(prompt) > H3_MAX_PROMPT_CHARS:
        raise ValidationError(f"prompt is {len(prompt)} chars; the maximum is {H3_MAX_PROMPT_CHARS}")
    if model not in H3_MODELS:
        raise ValidationError(f"unknown model {model!r}; use one of {', '.join(H3_MODELS)}")
    if (model, resolution) not in H3_PRICES:
        ok = sorted(r for (m, r) in H3_PRICES if m == model)
        raise ValidationError(f"{model} does not support {resolution}; supported: {', '.join(ok)}")
    if float(duration_s) != int(duration_s) or not (H3_MIN_DURATION <= int(duration_s) <= H3_MAX_DURATION):
        raise ValidationError(f"duration_s must be an integer {H3_MIN_DURATION}-{H3_MAX_DURATION}, got {duration_s}")
    duration = int(duration_s)

    is_ref = bool(n_ref_images or n_ref_videos or n_ref_audio)
    is_frames = first_frame or last_frame
    if is_ref and is_frames:
        raise ValidationError(
            "image-to-video (first/last frame) and reference-to-video inputs cannot be mixed in one request"
        )
    if last_frame and not first_frame:
        raise ValidationError("last_frame must be paired with first_frame")
    if n_ref_images > H3_MAX_REF_IMAGES:
        raise ValidationError(f"at most {H3_MAX_REF_IMAGES} reference images (got {n_ref_images})")
    if n_ref_videos > H3_MAX_REF_VIDEOS:
        raise ValidationError(f"at most {H3_MAX_REF_VIDEOS} reference videos (got {n_ref_videos})")
    if n_ref_audio > H3_MAX_REF_AUDIO:
        raise ValidationError(f"at most {H3_MAX_REF_AUDIO} reference audio files (got {n_ref_audio})")

    if is_frames:
        mode, final_ratio = "i2v", "adaptive"  # input image decides the ratio
    elif is_ref:
        mode = "r2v"
        final_ratio = ratio or "adaptive"
        if final_ratio == "adaptive" and model == "MiniMax-H3-Lite":
            raise ValidationError("MiniMax-H3-Lite does not support ratio 'adaptive'; pass a concrete ratio such as '9:16'")
        if final_ratio != "adaptive" and final_ratio not in H3_RATIOS:
            raise ValidationError(f"ratio must be adaptive or one of {', '.join(H3_RATIOS)}")
    else:
        mode = "t2v"
        if not ratio or ratio == "adaptive":
            raise ValidationError("text-to-video requires a concrete ratio (not 'adaptive'), e.g. '9:16'")
        if ratio not in H3_RATIOS:
            raise ValidationError(f"ratio must be one of {', '.join(H3_RATIOS)}")
        final_ratio = ratio
    return H3Plan(mode, model, resolution, duration, final_ratio)


# --------------------------------------------------------------------------- gates


def apply_gates(
    estimate_usd: float,
    *,
    confirm: bool,
    confirm_above_usd: float,
    monthly_budget_usd: float,
    month_spent_usd: float,
) -> dict[str, Any] | None:
    """Return a blocking response, or None if the call may proceed."""
    if month_spent_usd + estimate_usd > monthly_budget_usd + 1e-9:
        return {
            "refused": True,
            "reason": (
                f"Monthly budget exceeded: spent ${month_spent_usd:.2f} + estimate ${estimate_usd:.2f} "
                f"> budget ${monthly_budget_usd:.2f}. Raise monthly_budget_usd in ~/.video-studio/config.toml to proceed."
            ),
            "estimate_usd": estimate_usd,
            "month_spent_usd": round(month_spent_usd, 4),
            "monthly_budget_usd": monthly_budget_usd,
        }
    if estimate_usd > confirm_above_usd and not confirm:
        return {
            "needs_confirmation": True,
            "estimate_usd": estimate_usd,
            "confirm_above_usd": confirm_above_usd,
            "message": f"Estimated ${estimate_usd:.2f} is above the ${confirm_above_usd:.2f} threshold. Show this to the user and re-call with confirm=true if they agree.",
        }
    return None
