"""Provider clients against faked HTTP (httpx.MockTransport)."""

from __future__ import annotations

import json

import httpx
import pytest

from video_studio import providers
from video_studio.providers import ProviderError
from video_studio.providers.fal_longcat import FalLongCat
from video_studio.providers.minimax_h3 import MiniMaxH3, build_content


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    slept = []
    monkeypatch.setattr(providers, "SLEEP", slept.append)
    return slept


def client(handler):
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_minimax_submit_poll_success():
    seen = []

    def handler(req: httpx.Request):
        seen.append(req)
        if req.method == "POST":
            return httpx.Response(200, json={"task_id": "42"})
        return httpx.Response(200, json={"task": {
            "id": "42", "status": "succeeded", "content": {"url": "https://cdn/x.mp4"}, "resolution": "768P",
            "usage": {"total_seconds": 5, "input_seconds": 0, "output_seconds": 5, "input_image_count": 0}}})

    p = MiniMaxH3(client(handler), key="secret")
    remote = p.submit({"body": {"model": "MiniMax-H3"}})
    assert remote == {"task_id": "42"}
    res = p.poll(remote)
    assert res.status == "succeeded" and res.video_url == "https://cdn/x.mp4" and res.usage["output_seconds"] == 5
    assert seen[0].headers["authorization"] == "Bearer secret"
    assert str(seen[0].url) == "https://api.minimax.io/v2/video_generation"
    assert str(seen[1].url) == "https://api.minimax.io/v2/query/video_generation/42"


def test_minimax_poll_flat_format_and_failure():
    body = {"id": "1", "status": "failed", "error": {"code": "1026", "message": "sensitive content"}}
    p = MiniMaxH3(client(lambda r: httpx.Response(200, json=body)), key="k")
    res = p.poll({"task_id": "1"})
    assert res.status == "failed" and res.error == "sensitive content"


def test_429_is_retried_with_backoff(no_sleep):
    calls = {"n": 0}

    def handler(req):
        calls["n"] += 1
        if calls["n"] < 3:
            return httpx.Response(429, json={"type": "error", "error": {"type": "rate_limit_error", "message": "slow down"}})
        return httpx.Response(200, json={"task_id": "9"})

    assert MiniMaxH3(client(handler), key="k").submit({"body": {}}) == {"task_id": "9"}
    assert calls["n"] == 3 and len(no_sleep) == 2 and no_sleep[1] >= no_sleep[0]


def test_5xx_exhausts_retries():
    p = MiniMaxH3(client(lambda r: httpx.Response(500, json={"error": {"message": "boom"}})), key="k")
    with pytest.raises(ProviderError) as e:
        p.submit({"body": {}})
    assert e.value.kind == "retry_exhausted" and "boom" in str(e.value)


@pytest.mark.parametrize("status,kind", [(402, "credit"), (400, "validation"), (422, "validation"), (401, "auth")])
def test_error_mapping(status, kind):
    body = {"type": "error", "error": {"type": "x", "message": "the message", "http_code": str(status)}, "request_id": "r"}
    p = MiniMaxH3(client(lambda r: httpx.Response(status, json=body)), key="k")
    with pytest.raises(ProviderError) as e:
        p.submit({"body": {}})
    assert e.value.kind == kind and "the message" in str(e.value)


def test_minimax_cancel_and_list():
    def handler(req):
        if req.method == "DELETE":
            return httpx.Response(200, json={"task_id": "5", "action": "cancelled", "status": "cancelled"})
        return httpx.Response(200, json={"items": [{"id": "5"}], "total": 1})

    p = MiniMaxH3(client(handler), key="k")
    assert p.cancel({"task_id": "5"})["cancelled"] is True
    assert p.list_remote(5, "queued") == [{"id": "5"}]


def test_minimax_upload_returns_mm_file(tmp_path):
    f = tmp_path / "a.mp4"
    f.write_bytes(b"x" * 10)
    p = MiniMaxH3(client(lambda r: httpx.Response(200, json={"file": {"file_id": 777}, "base_resp": {"status_code": 0}})), key="k")
    assert p.upload_file(f) == "mm_file://777"


def test_build_content_roles():
    c = build_content("t", first_frame="a", last_frame="b")
    assert [(i["type"], i.get("role")) for i in c] == [("text", None), ("image_url", "first_frame"), ("image_url", "last_frame")]
    c = build_content("t", ref_images=["i"], ref_videos=["v"], ref_audio=["a"])
    assert [(i["type"], i["role"]) for i in c[1:]] == [
        ("image_url", "reference_image"), ("video_url", "reference_video"), ("audio_url", "reference_audio")]


def test_fal_queue_flow():
    def handler(req: httpx.Request):
        url = str(req.url)
        if req.method == "POST":
            assert url == "https://queue.fal.run/fal-ai/longcat-video/text-to-video/720p"
            assert req.headers["authorization"] == "Key fk"
            assert json.loads(req.content)["prompt"] == "p"
            return httpx.Response(200, json={
                "request_id": "r1", "status_url": "https://queue.fal.run/x/requests/r1/status",
                "response_url": "https://queue.fal.run/x/requests/r1", "cancel_url": "https://queue.fal.run/x/requests/r1/cancel"})
        if url.endswith("/status"):
            return httpx.Response(200, json={"status": states.pop(0)})
        return httpx.Response(200, json={"video": {"url": "https://v3.fal.media/a.mp4"}, "seed": 11, "prompt": "p"})

    states = ["IN_QUEUE", "IN_PROGRESS", "COMPLETED"]
    p = FalLongCat(client(handler), key="fk")
    remote = p.submit({"endpoint": "fal-ai/longcat-video/text-to-video/720p", "input": {"prompt": "p"}})
    assert [p.poll(remote).status for _ in range(2)] == ["queued", "running"]
    done = p.poll(remote)
    assert done.status == "succeeded" and done.video_url.endswith("a.mp4") and done.seed == 11


def test_fal_failed_job_result():
    def handler(req):
        if str(req.url).endswith("/status"):
            return httpx.Response(200, json={"status": "COMPLETED"})
        return httpx.Response(422, json={"detail": [{"msg": "content policy violation"}]})

    res = FalLongCat(client(handler), key="k").poll({"task_id": "r", "endpoint": "e", "status_url": "https://q/e/requests/r/status"})
    assert res.status == "failed" and "content policy" in res.error


def test_fal_missing_key_names_env_var(monkeypatch):
    monkeypatch.delenv("FAL_KEY", raising=False)
    from video_studio.config import MissingKeyError

    with pytest.raises(MissingKeyError, match="FAL_KEY"):
        FalLongCat(client(lambda r: httpx.Response(200)), key=None).submit({"endpoint": "e", "input": {}})


def test_unexpanded_placeholder_counts_as_missing(monkeypatch):
    monkeypatch.setenv("MINIMAX_API_KEY", "${MINIMAX_API_KEY}")
    from video_studio.config import MissingKeyError, require_key

    with pytest.raises(MissingKeyError, match="MINIMAX_API_KEY"):
        require_key("MINIMAX_API_KEY")
