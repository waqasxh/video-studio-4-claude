from __future__ import annotations

import pytest

from video_studio import pricing
from video_studio.ledger import Ledger


@pytest.mark.parametrize(
    "model,res,out,inp,img",
    [(m, r, *rates) for (m, r), rates in pricing.H3_PRICES.items()],
)
def test_h3_estimate_every_row(model, res, out, inp, img):
    e = pricing.estimate_h3(model, res, duration_s=5, input_video_s=10, input_images=2)
    assert e["output_usd"] == pytest.approx(5 * out)
    assert e["input_video_usd"] == pytest.approx(10 * inp)
    assert e["input_images_usd"] == pytest.approx(2 * img)
    assert e["total_usd"] == pytest.approx(5 * out + 10 * inp + 2 * img, abs=1e-4)


def test_spec_price_table_values():
    p = pricing.H3_PRICES
    assert p[("MiniMax-H3", "2K")] == (0.13, 0.13, 0.04)
    assert p[("MiniMax-H3", "768P")] == (0.08, 0.08, 0.04)
    assert p[("MiniMax-H3-Highspeed", "768P")] == (0.06, 0.06, 0.03)
    assert p[("MiniMax-H3-Highspeed", "480P")] == (0.04, 0.04, 0.03)
    assert p[("MiniMax-H3-Lite", "768P")] == (0.04, 0.04, 0.02)
    assert p[("MiniMax-H3-Lite", "480P")] == (0.025, 0.025, 0.02)


def test_h3_actual_cost_from_usage():
    usage = {"output_seconds": 5, "input_seconds": 8, "input_image_count": 1}
    assert pricing.h3_actual_cost("MiniMax-H3", "768P", usage) == pytest.approx(5 * 0.08 + 8 * 0.08 + 0.04)


def test_unsupported_resolution():
    with pytest.raises(ValueError):
        pricing.estimate_h3("MiniMax-H3-Lite", "2K", 5)


def test_frames_seconds_conversion():
    assert pricing.fal_num_frames(5, 30) == 150
    assert pricing.fal_num_frames(5, 15) == 75
    assert pricing.fal_num_frames(0.1, 30) == pricing.FAL_MIN_FRAMES  # clamped up
    assert pricing.fal_num_frames(10_000, 30) == pricing.FAL_MAX_FRAMES  # clamped down
    assert pricing.fal_billed_seconds(162, 30) == pytest.approx(5.4)


def test_fal_example_from_spec():
    # 162 frames at 30 fps = 5.4 s ~ $0.22
    secs = pricing.fal_billed_seconds(162, 30)
    assert secs * 0.04 == pytest.approx(0.216)


@pytest.mark.parametrize(
    "quality,speed,rate,fps",
    [("draft", "normal", 0.025, 15), ("final", "normal", 0.04, 30), ("draft", "fast", 0.005, 15), ("final", "fast", 0.01, 30)],
)
def test_fal_tiers(quality, speed, rate, fps):
    e = pricing.estimate_fal(quality, speed, 5)
    assert e["rate_usd_per_s"] == rate
    assert e["num_frames"] == round(5 * fps)
    assert e["total_usd"] == pytest.approx(5 * rate)


def test_fal_endpoints():
    assert pricing.fal_endpoint("draft", "normal", False) == "fal-ai/longcat-video/text-to-video/480p"
    assert pricing.fal_endpoint("final", "normal", True) == "fal-ai/longcat-video/image-to-video/720p"
    assert pricing.fal_endpoint("final", "fast", False) == "fal-ai/longcat-video/distilled/text-to-video/720p"


def test_generic_estimate_cost():
    assert pricing.estimate_cost("longcat", resolution="480p", duration_s=2)["total_usd"] == pytest.approx(0.05)
    assert pricing.estimate_cost("minimax", "MiniMax-H3-Lite", "480P", 4)["total_usd"] == pytest.approx(0.10)
    with pytest.raises(ValueError):
        pricing.estimate_cost("nope")


def test_ledger_aggregation(tmp_path):
    from datetime import datetime, timezone

    led = Ledger(tmp_path / "ledger.jsonl")
    d = lambda day: datetime(2026, 11, day, 12, tzinfo=timezone.utc)  # noqa: E731
    led.append(provider="minimax", model="MiniMax-H3", estimated_usd=0.4, actual_usd=0.40, job_id="a", ts=d(1))
    led.append(provider="minimax", model="MiniMax-H3-Lite", estimated_usd=0.2, actual_usd=0.16, job_id="b", ts=d(1))
    led.append(provider="longcat", model="longcat-720p", estimated_usd=0.2, actual_usd=0.22, job_id="c", ts=d(2))
    led.append(provider="longcat", model="longcat-720p", estimated_usd=1, actual_usd=1, job_id="old",
               ts=datetime(2026, 10, 30, tzinfo=timezone.utc))
    rep = led.report("2026-11")
    assert rep["total_usd"] == pytest.approx(0.78)
    assert rep["calls"] == 3
    assert rep["by_provider"] == {"longcat": 0.22, "minimax": 0.56}
    assert rep["by_day"] == {"2026-11-01": 0.56, "2026-11-02": 0.22}
    assert led.month_total("2026-11") == pytest.approx(0.78)
    assert sum(rep["by_model"].values()) == pytest.approx(rep["total_usd"])
