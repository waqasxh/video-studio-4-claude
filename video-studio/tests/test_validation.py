from __future__ import annotations

import shutil
import subprocess

import pytest

from video_studio import media, pricing
from video_studio.pricing import ValidationError, validate_h3_request

BASE = dict(prompt="a bowl of ramen", model="MiniMax-H3", resolution="768P", duration_s=5, ratio="9:16")


def v(**kw):
    return validate_h3_request(**{**BASE, **kw})


def test_t2v_ok_and_modes():
    assert v().mode == "t2v"
    assert v(first_frame=True).mode == "i2v"
    assert v(first_frame=True, last_frame=True).ratio == "adaptive"  # image decides the ratio
    assert v(n_ref_images=1, ratio=None).mode == "r2v"
    assert v(n_ref_images=1, ratio=None).ratio == "adaptive"


@pytest.mark.parametrize("ratio", [None, "adaptive", "5:4"])
def test_t2v_needs_concrete_ratio(ratio):
    with pytest.raises(ValidationError):
        v(ratio=ratio)


@pytest.mark.parametrize("dur", [3, 16, 4.5, 0])
def test_duration_range(dur):
    with pytest.raises(ValidationError):
        v(duration_s=dur)


@pytest.mark.parametrize("model", ["MiniMax-H3-Lite", "MiniMax-H3-Highspeed"])
def test_2k_only_flagship(model):
    with pytest.raises(ValidationError):
        v(model=model, resolution="2K")
    assert v(model="MiniMax-H3", resolution="2K").resolution == "2K"


def test_lite_no_adaptive_for_reference():
    with pytest.raises(ValidationError, match="adaptive"):
        v(model="MiniMax-H3-Lite", n_ref_images=1, ratio=None)
    assert v(model="MiniMax-H3-Lite", n_ref_images=1, ratio="9:16").ratio == "9:16"


def test_cannot_mix_i2v_and_reference():
    with pytest.raises(ValidationError, match="cannot be mixed"):
        v(first_frame=True, n_ref_images=1)
    with pytest.raises(ValidationError, match="cannot be mixed"):
        v(last_frame=True, first_frame=True, n_ref_videos=1)


def test_last_frame_needs_first_frame():
    with pytest.raises(ValidationError, match="paired"):
        v(last_frame=True)


@pytest.mark.parametrize("kw", [dict(n_ref_images=10), dict(n_ref_videos=4), dict(n_ref_audio=4)])
def test_reference_counts(kw):
    with pytest.raises(ValidationError):
        v(ratio=None, **kw)


def test_prompt_rules():
    with pytest.raises(ValidationError):
        v(prompt="  ")
    with pytest.raises(ValidationError):
        v(prompt="x" * 7001)
    assert v(prompt="x" * 7000)


def info(**kw):
    d = dict(path="clip.mp4", kind="video", size_bytes=10 * media.MB, duration_s=10, width=1920, height=1080,
             fps=30, container="mp4", vcodec="h264", acodec="aac")
    return media.MediaInfo(**{**d, **kw})


def test_reference_video_ok_needs_no_work():
    p = media.plan_video(info())
    assert not p.needs_work and p.effective_s == 10


def test_reference_video_too_long_asks_for_trim():
    with pytest.raises(media.MediaError, match="2-15s"):
        media.plan_video(info(duration_s=20))
    p = media.plan_video(info(duration_s=20), 2, 8)
    assert p.trim and p.effective_s == pytest.approx(6)


def test_reference_video_too_short_and_bad_geometry():
    with pytest.raises(media.MediaError):
        media.plan_video(info(duration_s=1.5))
    with pytest.raises(media.MediaError, match="256-5760"):
        media.plan_video(info(width=200, height=200))
    with pytest.raises(media.MediaError, match="aspect"):
        media.plan_video(info(width=3000, height=1000))


def test_reference_video_reencode_reasons():
    p = media.plan_video(info(vcodec="vp9", acodec="opus", container="webm", fps=20, size_bytes=60 * media.MB))
    text = " ".join(p.reencode_reasons)
    assert all(s in text for s in ("container", "video codec", "audio codec", "frame rate", "50 MB"))
    assert p.needs_work


def test_reference_total_limit():
    plans = [media.plan_video(info(duration_s=9)), media.plan_video(info(duration_s=9))]
    with pytest.raises(media.MediaError, match="combined"):
        media.check_reference_set(plans)
    assert media.check_reference_set(plans[:1]) == 9


def test_gates():
    kw = dict(confirm_above_usd=0.5, monthly_budget_usd=10, month_spent_usd=0)
    assert pricing.apply_gates(0.5, confirm=False, **kw) is None  # at the threshold is fine
    g = pricing.apply_gates(0.51, confirm=False, **kw)
    assert g["needs_confirmation"] and g["estimate_usd"] == 0.51
    assert pricing.apply_gates(0.51, confirm=True, **kw) is None
    over = pricing.apply_gates(0.1, confirm=True, **{**kw, "month_spent_usd": 9.95})
    assert over["refused"] and "budget" in over["reason"].lower()


needs_ffmpeg = pytest.mark.skipif(not (shutil.which("ffmpeg") and shutil.which("ffprobe")), reason="ffmpeg not installed")


@pytest.fixture
def clip20(tmp_path):
    out = tmp_path / "src" / "cook.mp4"
    out.parent.mkdir()
    subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc=duration=20:size=640x360:rate=30",
         "-f", "lavfi", "-i", "sine=duration=20", "-c:v", "libx264", "-c:a", "aac", "-pix_fmt", "yuv420p", str(out)],
        check=True,
    )
    return out


@needs_ffmpeg
def test_real_clip_probe_trim_and_source_untouched(clip20, tmp_path):
    before = (clip20.stat().st_size, clip20.stat().st_mtime_ns)
    i = media.probe_media(clip20, "video")
    assert i.duration_s == pytest.approx(20, abs=0.5) and i.vcodec == "h264"
    with pytest.raises(media.MediaError):
        media.plan_video(i)  # 20s > 15s
    plan = media.plan_video(i, 2, 7)
    work = tmp_path / "videos" / ".work"
    out = media.materialize_video(plan, work)
    assert out.parent == work and out.is_file()
    assert media.probe_media(out, "video").duration_s == pytest.approx(5, abs=0.4)
    assert (clip20.stat().st_size, clip20.stat().st_mtime_ns) == before
