"""MiniMax H3 provider (Video Generation V2, async)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx

from ..config import require_key
from . import PollResult, ProviderError, request_with_retry

BASE_URL = "https://api.minimax.io"
_STATUSES = {"queued", "running", "succeeded", "failed", "cancelled"}


def build_content(
    prompt: str,
    *,
    first_frame: str | None = None,
    last_frame: str | None = None,
    ref_images: list[str] | None = None,
    ref_videos: list[str] | None = None,
    ref_audio: list[str] | None = None,
) -> list[dict[str, Any]]:
    """Build the V2 `content` array. Values are URLs / mm_file:// / data URIs."""
    content: list[dict[str, Any]] = [{"type": "text", "text": prompt}]
    if first_frame:
        content.append({"type": "image_url", "image_url": {"url": first_frame}, "role": "first_frame"})
    if last_frame:
        content.append({"type": "image_url", "image_url": {"url": last_frame}, "role": "last_frame"})
    for url in ref_images or []:
        content.append({"type": "image_url", "image_url": {"url": url}, "role": "reference_image"})
    for url in ref_videos or []:
        content.append({"type": "video_url", "video_url": {"url": url}, "role": "reference_video"})
    for url in ref_audio or []:
        content.append({"type": "audio_url", "audio_url": {"url": url}, "role": "reference_audio"})
    return content


class MiniMaxH3:
    name = "minimax"

    def __init__(self, client: httpx.Client | None = None, key: str | None = None):
        self._key = key
        self.client = client or httpx.Client(timeout=60.0)

    @property
    def key(self) -> str:
        if self._key is None:
            self._key = require_key("MINIMAX_API_KEY")
        return self._key

    def _auth(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.key}"}

    # ------------------------------------------------------------------ files
    def upload_file(self, path: Path) -> str:
        """Upload via the file API and return an mm_file:// reference (valid 7 days)."""
        with path.open("rb") as fh:
            resp = request_with_retry(
                self.client, "POST", f"{BASE_URL}/v1/files/upload", headers=self._auth(),
                data={"purpose": "video_generation_input"}, files={"file": (path.name, fh)},
                timeout=600.0,
            )
        body = resp.json()
        base = body.get("base_resp") or {}
        if base.get("status_code", 0) != 0:
            raise ProviderError(f"MiniMax file upload failed: {base.get('status_msg', body)}", "validation")
        return f"mm_file://{body['file']['file_id']}"

    # ------------------------------------------------------------------ jobs
    def submit(self, params: dict[str, Any]) -> dict[str, Any]:
        resp = request_with_retry(
            self.client, "POST", f"{BASE_URL}/v2/video_generation", headers=self._auth(), json=params["body"]
        )
        body = resp.json()
        task_id = body.get("task_id") or (body.get("task") or {}).get("id")
        if not task_id:
            raise ProviderError(f"MiniMax did not return a task_id: {str(body)[:200]}")
        return {"task_id": str(task_id)}

    def poll(self, remote: dict[str, Any]) -> PollResult:
        resp = request_with_retry(
            self.client, "GET", f"{BASE_URL}/v2/query/video_generation/{remote['task_id']}", headers=self._auth()
        )
        body = resp.json()
        task = body.get("task", body)
        status = task.get("status", "running")
        if status not in _STATUSES:
            status = "running"
        err = task.get("error") or {}
        return PollResult(
            status,
            video_url=(task.get("content") or {}).get("url"),
            usage=task.get("usage") or {},
            error=(err.get("message") if isinstance(err, dict) else str(err)) if err else None,
            raw={"resolution": task.get("resolution"), "duration": task.get("duration"), "ratio": task.get("ratio")},
        )

    def cancel(self, remote: dict[str, Any]) -> dict[str, Any]:
        """DELETE cancels queued tasks only; running tasks cannot be cancelled."""
        resp = request_with_retry(
            self.client, "DELETE", f"{BASE_URL}/v2/video_generation/{remote['task_id']}", headers=self._auth()
        )
        body = resp.json()
        return {"cancelled": body.get("status") == "cancelled", "response": body}

    def list_remote(self, limit: int = 20, status: str | None = None) -> list[dict[str, Any]]:
        params: dict[str, Any] = {"page_num": 1, "page_size": limit}
        if status:
            params["filter.status"] = status
        resp = request_with_retry(
            self.client, "GET", f"{BASE_URL}/v2/query/video_generation", headers=self._auth(), params=params
        )
        return resp.json().get("items", [])
