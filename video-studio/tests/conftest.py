from __future__ import annotations

import sys
from pathlib import Path

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))

from video_studio import jobs  # noqa: E402
from video_studio.config import Config  # noqa: E402
from video_studio.ledger import Ledger  # noqa: E402
from video_studio.providers import PollResult  # noqa: E402


class FakeProvider:
    """Records every call; `polls` are returned in order (the last one repeats)."""

    key = "test-key"

    def __init__(self, polls=None):
        self.polls = list(polls or [])
        self.calls: list[tuple] = []

    def submit(self, params):
        self.calls.append(("submit", params))
        return {"task_id": "task-1"}

    def poll(self, remote):
        self.calls.append(("poll", remote))
        return self.polls.pop(0) if len(self.polls) > 1 else self.polls[0]

    def cancel(self, remote):
        self.calls.append(("cancel", remote))
        return {"cancelled": True}

    def upload_image(self, path):
        self.calls.append(("upload_image", str(path)))
        return "https://fal.test/uploaded.png"

    def upload_file(self, path):
        self.calls.append(("upload_file", str(path)))
        return "mm_file://123"


def ok_result(seconds=5, **kw):
    return PollResult(
        "succeeded", video_url="https://cdn.test/out.mp4", seed=7,
        usage={"output_seconds": seconds, "input_seconds": 0, "input_image_count": 0, **kw},
    )


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("VIDEO_STUDIO_HOME", str(tmp_path / "home"))
    return tmp_path / "home"


@pytest.fixture
def make_rt(tmp_path, home):
    def _make(fake_mm=None, fake_fal=None, **cfg_kw):
        cfg = Config(output_dir=str(tmp_path / "videos"), **cfg_kw)
        clock = [0.0]
        rt = jobs.Runtime(
            cfg=cfg,
            ledger=Ledger(cfg.ledger_path),
            store=jobs.JobStore(cfg.jobs_path),
            provider_factories={
                "minimax": lambda: fake_mm if fake_mm is not None else pytest.fail("minimax provider must not be used"),
                "longcat": lambda: fake_fal if fake_fal is not None else pytest.fail("fal provider must not be used"),
            },
            sleep=lambda s: clock.__setitem__(0, clock[0] + s),
            clock=lambda: clock[0],
            http=httpx.Client(transport=httpx.MockTransport(lambda req: httpx.Response(200, content=b"fake-mp4-bytes"))),
        )
        return rt

    return _make
