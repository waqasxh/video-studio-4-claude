"""End-to-end flow through the tool implementations with a fake provider (no network)."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from conftest import FakeProvider, ok_result
from video_studio import jobs, main
from video_studio.config import MissingKeyError
from video_studio.providers import PollResult

RUNNING = PollResult("running")


def h3(rt, **kw):
    args = dict(prompt="ramen steam", first_frame=None, last_frame=None, model="MiniMax-H3-Lite", resolution="480P",
                duration_s=4, ratio="9:16", generate_audio=False, dry_run=False, confirm=False, wait=True, timeout_s=60)
    return main.do_h3_generate(rt, **{**args, **kw})


def longcat(rt, **kw):
    args = dict(prompt="city timelapse", image=None, quality="draft", aspect_ratio=None, duration_s=2, seed=None,
                negative_prompt=None, speed="normal", dry_run=False, confirm=False, wait=True, timeout_s=60)
    return main.do_longcat_generate(rt, **{**args, **kw})


def test_dry_run_never_calls_a_paid_endpoint(make_rt):
    rt = make_rt()  # any provider use would pytest.fail
    r = h3(rt, dry_run=True)
    assert r["dry_run"] and r["estimate_usd"] == pytest.approx(0.10)
    r = longcat(rt, dry_run=True, quality="final", duration_s=5)
    assert r["dry_run"] and r["estimate_usd"] == pytest.approx(0.20)
    assert not rt.store.all()


def test_above_threshold_needs_confirmation_and_never_calls_api(make_rt):
    rt = make_rt()  # default threshold $0.50
    r = h3(rt, model="MiniMax-H3", resolution="768P", duration_s=10)  # $0.80
    assert r["needs_confirmation"] is True and r["estimate_usd"] == pytest.approx(0.80)
    assert not rt.store.all()


def test_confirm_allows_call(make_rt):
    fake = FakeProvider([ok_result(10)])
    rt = make_rt(fake_mm=fake)
    r = h3(rt, model="MiniMax-H3", resolution="768P", duration_s=10, confirm=True)
    assert r["status"] == "succeeded" and r["actual_usd"] == pytest.approx(0.80)
    body = fake.calls[0][1]["body"]
    assert body["duration"] == 10 and body["generate_audio"] is False and body["ratio"] == "9:16"


def test_monthly_budget_refusal(make_rt):
    rt = make_rt(monthly_budget_usd=0.15)
    rt.ledger.append(provider="minimax", model="m", estimated_usd=0.1, actual_usd=0.10, job_id="x")
    r = h3(rt)  # $0.10 more -> 0.20 > 0.15, even with confirm
    assert r["refused"] and "budget" in r["summary"].lower()
    assert h3(rt, confirm=True).get("refused")


def test_pending_jobs_count_against_budget(make_rt):
    fake = FakeProvider([RUNNING])
    rt = make_rt(fake_mm=fake, monthly_budget_usd=0.15)
    assert h3(rt, wait=False)["status"] == "running"  # $0.10 committed, unbilled
    assert h3(rt, wait=False).get("refused")  # second would exceed 0.15


def test_success_writes_mp4_sidecar_ledger_and_spend_matches(make_rt, tmp_path):
    fake = FakeProvider([ok_result(4)])
    rt = make_rt(fake_mm=fake)
    r = h3(rt)
    mp4, side = Path(r["path"]), Path(r["sidecar"])
    assert mp4.read_bytes() == b"fake-mp4-bytes" and mp4.suffix == ".mp4"
    assert mp4.name.startswith("minimax_ramen-steam_") and r["job_id"] in mp4.name
    assert mp4.parent.parent == tmp_path / "videos"
    meta = json.loads(side.read_text())
    assert meta["prompt"] == "ramen steam" and meta["estimated_usd"] == pytest.approx(0.10)
    assert meta["actual_usd"] == pytest.approx(0.10) and meta["provider_task_id"] == "task-1"
    assert meta["params"]["resolution"] == "480P" and "output_video" in meta["source_urls"]
    rows = rt.ledger.rows()
    assert len(rows) == 1 and rows[0]["job_id"] == r["job_id"]
    rep = main.do_spend_report(rt, None)
    assert rep["total_usd"] == pytest.approx(sum(x["actual_usd"] for x in rows))


def test_timeout_returns_job_id_then_check_job_finishes(make_rt):
    fake = FakeProvider([RUNNING])
    rt = make_rt(fake_mm=fake)
    r = h3(rt, timeout_s=12)
    assert r["status"] == "running" and r["job_id"] and "path" not in r
    polls = [c for c in fake.calls if c[0] == "poll"]
    assert 2 <= len(polls) <= 4  # polled with backoff, did not spin
    assert rt.clock() <= 12 + 1e-6  # never slept past the timeout
    fake.polls = [ok_result(4)]
    done = jobs.check_job(rt, r["job_id"])
    assert done["status"] == "succeeded" and Path(done["path"]).is_file()
    assert jobs.check_job(rt, r["job_id"])["path"] == done["path"]  # idempotent
    assert len(rt.ledger.rows()) == 1  # not double-billed in the ledger


def test_wait_false_returns_immediately(make_rt):
    fake = FakeProvider([RUNNING])
    rt = make_rt(fake_mm=fake)
    r = h3(rt, wait=False)
    assert r["status"] == "running" and not [c for c in fake.calls if c[0] == "poll"]


def test_failed_job_is_not_billed(make_rt):
    rt = make_rt(fake_mm=FakeProvider([PollResult("failed", error="sensitive content")]))
    r = h3(rt)
    assert r["status"] == "failed" and "sensitive" in r["error"]
    assert rt.ledger.rows() == []


def test_missing_keys_name_the_env_var_and_other_provider_still_works(make_rt, monkeypatch):
    def no_key():
        raise MissingKeyError("MINIMAX_API_KEY is not set. Set the MINIMAX_API_KEY environment variable and restart Claude Code.")

    fal = FakeProvider([ok_result(2)])
    rt = make_rt(fake_fal=fal)
    rt.provider_factories["minimax"] = no_key
    r = h3(rt)
    assert r["ok"] is False and "MINIMAX_API_KEY" in r["error"]
    assert longcat(rt)["status"] == "succeeded"  # LongCat unaffected


def test_longcat_request_shape_and_cost(make_rt):
    fal = FakeProvider([PollResult("succeeded", video_url="https://cdn.test/a.mp4", seed=3)])
    rt = make_rt(fake_fal=fal)
    r = longcat(rt, quality="final", duration_s=5, seed=42, negative_prompt="blur")
    sub = fal.calls[0][1]
    assert sub["endpoint"].endswith("text-to-video/720p")
    assert sub["input"] == {"prompt": "city timelapse", "num_frames": 150, "fps": 30, "aspect_ratio": "9:16",
                            "negative_prompt": "blur", "seed": 42}
    assert r["estimate_usd"] == pytest.approx(0.20)


def test_longcat_image_to_video_uploads_local_image(make_rt, tmp_path):
    img = tmp_path / "a.png"
    img.write_bytes(b"png")
    fal = FakeProvider([PollResult("succeeded", video_url="https://cdn.test/a.mp4")])
    rt = make_rt(fake_fal=fal)
    longcat(rt, image=str(img), speed="fast")
    sub = fal.calls[1][1]  # calls[0] is the upload
    assert fal.calls[0][0] == "upload_image"
    assert sub["endpoint"] == "fal-ai/longcat-video/distilled/image-to-video/480p"
    assert sub["input"]["image_url"] == "https://fal.test/uploaded.png" and "aspect_ratio" not in sub["input"]


def test_validation_errors_are_returned_not_raised(make_rt):
    rt = make_rt()
    r = h3(rt, duration_s=3)
    assert r["ok"] is False and r["error_type"] == "validation"
    assert longcat(rt, aspect_ratio="4:3")["ok"] is False


def test_cancel_job(make_rt):
    fake = FakeProvider([RUNNING])
    rt = make_rt(fake_mm=fake)
    r = h3(rt, wait=False)
    c = jobs.cancel_job(rt, r["job_id"])
    assert c["ok"] and rt.store.get(r["job_id"])["status"] == "cancelled"
    assert rt.store.pending_estimate_usd() == 0


needs_ffmpeg = pytest.mark.skipif(not (shutil.which("ffmpeg") and shutil.which("ffprobe")), reason="ffmpeg not installed")


@pytest.fixture
def clips(tmp_path):
    d = tmp_path / "src"
    d.mkdir()
    out = {}
    for name, secs in (("long", 20), ("ten", 10)):
        p = d / f"{name}.mp4"
        subprocess.run(
            ["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", f"testsrc=duration={secs}:size=640x360:rate=30",
             "-c:v", "libx264", "-pix_fmt", "yuv420p", str(p)], check=True)
        out[name] = p
    return out


def ref(rt, **kw):
    args = dict(instruction="restyle", videos=None, images=None, audio=None, trim=None, model=None, resolution=None,
                duration_s=None, ratio=None, generate_audio=None, dry_run=False, confirm=False, wait=True, timeout_s=60)
    return main.do_h3_reference_edit(rt, **{**args, **kw})


@needs_ffmpeg
def test_cooking_clip_over_15s_is_caught_before_any_provider_use(make_rt, clips):
    rt = make_rt()  # provider use would pytest.fail
    r = ref(rt, videos=[str(clips["long"])], confirm=True)
    assert r["ok"] is False and "2-15s" in r["error"] and r["details"]["clip"]["duration_s"] > 15
    r = ref(rt, videos=[str(clips["ten"]), str(clips["ten"])], ratio="9:16")
    assert r["ok"] is False and "combined" in r["error"]


@needs_ffmpeg
def test_reference_edit_dry_run_counts_input_plus_output_seconds(make_rt, clips):
    rt = make_rt()
    r = ref(rt, videos=[str(clips["long"])], trim=[{"start_s": 0, "end_s": 5}], dry_run=True, ratio="9:16")
    # 5 s input + 5 s output at 768P ($0.08/s each) = $0.80
    assert r["dry_run"] and r["estimate"]["input_video_seconds"] == 5 and r["estimate_usd"] == pytest.approx(0.80)
    assert r["clips"][0]["will_trim"] is True and r["would_need_confirmation"] is True


@needs_ffmpeg
def test_reference_edit_sends_trimmed_work_copy_and_keeps_source(make_rt, clips, tmp_path):
    fake = FakeProvider([ok_result(5, input_seconds=5)])
    rt = make_rt(fake_mm=fake)
    src = clips["long"]
    before = (src.stat().st_size, src.stat().st_mtime_ns)
    r = ref(rt, videos=[str(src)], trim=[{"start_s": 1, "end_s": 6}], ratio="9:16", confirm=True)
    assert r["status"] == "succeeded" and r["actual_usd"] == pytest.approx(0.80)
    body = fake.calls[0][1]["body"]
    types = [(c["type"], c.get("role")) for c in body["content"]]
    assert types == [("text", None), ("video_url", "reference_video")]
    assert body["content"][1]["video_url"]["url"].startswith("data:video/mp4;base64,")
    assert (tmp_path / "videos" / ".work").is_dir()
    assert (src.stat().st_size, src.stat().st_mtime_ns) == before


@needs_ffmpeg
def test_large_inputs_use_file_upload_api(make_rt, clips, monkeypatch):
    monkeypatch.setattr(main.media, "MAX_BODY_BYTES_B64", 1000)  # force the "too big for base64" path
    fake = FakeProvider([ok_result(10, input_seconds=10)])
    rt = make_rt(fake_mm=fake)
    ref(rt, videos=[str(clips["ten"])], ratio="9:16", confirm=True)
    assert fake.calls[0][0] == "upload_file"
    assert fake.calls[1][1]["body"]["content"][1]["video_url"]["url"] == "mm_file://123"
