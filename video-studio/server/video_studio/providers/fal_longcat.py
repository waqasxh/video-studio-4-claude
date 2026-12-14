"""fal.ai LongCat-Video provider (queue API over plain HTTP; fal-client only for file upload)."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import httpx

from ..config import require_key
from ..media import data_uri
from . import PollResult, ProviderError, request_with_retry

QUEUE_BASE = "https://queue.fal.run"
_STATUS = {"IN_QUEUE": "queued", "IN_PROGRESS": "running"}


class FalLongCat:
    name = "longcat"

    def __init__(self, client: httpx.Client | None = None, key: str | None = None):
        self._key = key
        self.client = client or httpx.Client(timeout=30.0)

    @property
    def key(self) -> str:
        if self._key is None:
            self._key = require_key("FAL_KEY")
        return self._key

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Key {self.key}", "Content-Type": "application/json"}

    # ------------------------------------------------------------------ uploads
    def upload_image(self, path: Path) -> str:
        """Upload a local image to fal storage, falling back to a data URI for small files."""
        try:
            import fal_client

            os.environ.setdefault("FAL_KEY", self.key)
            return fal_client.SyncClient(key=self.key).upload_file(str(path))
        except Exception as exc:  # noqa: BLE001 - fall back rather than fail a paid flow
            if path.stat().st_size <= 8 * 1024 * 1024:
                return data_uri(path)
            raise ProviderError(f"could not upload {path.name} to fal storage: {exc}") from exc

    # ------------------------------------------------------------------ jobs
    def submit(self, params: dict[str, Any]) -> dict[str, Any]:
        endpoint = params["endpoint"]
        resp = request_with_retry(
            self.client, "POST", f"{QUEUE_BASE}/{endpoint}", headers=self._headers(), json=params["input"]
        )
        body = resp.json()
        if "request_id" not in body:
            raise ProviderError(f"fal did not return a request_id: {str(body)[:200]}")
        return {
            "task_id": body["request_id"],
            "endpoint": endpoint,
            "status_url": body.get("status_url"),
            "response_url": body.get("response_url"),
            "cancel_url": body.get("cancel_url"),
        }

    def poll(self, remote: dict[str, Any]) -> PollResult:
        status_url = remote.get("status_url") or f"{QUEUE_BASE}/{remote['endpoint']}/requests/{remote['task_id']}/status"
        resp = request_with_retry(self.client, "GET", status_url, headers=self._headers())
        body = resp.json()
        raw_status = str(body.get("status", "")).upper()
        if raw_status in _STATUS:
            return PollResult(_STATUS[raw_status], raw=body)
        if raw_status != "COMPLETED":
            return PollResult("running", raw=body)
        if body.get("error"):
            return PollResult("failed", error=str(body["error"])[:400], raw=body)
        response_url = remote.get("response_url") or status_url.removesuffix("/status")
        try:
            res = request_with_retry(self.client, "GET", response_url, headers=self._headers(), retries=2)
        except ProviderError as exc:
            if exc.kind in ("validation", "other"):  # the job itself failed
                return PollResult("failed", error=str(exc))
            raise  # transient: leave the job running so check_job can retry
        out = res.json()
        url = (out.get("video") or {}).get("url")
        if not url:
            return PollResult("failed", error=f"fal returned no video: {str(out)[:200]}", raw=out)
        return PollResult("succeeded", video_url=url, seed=out.get("seed"), raw={k: v for k, v in out.items() if k != "video"})

    def cancel(self, remote: dict[str, Any]) -> dict[str, Any]:
        url = remote.get("cancel_url")
        if not url:
            raise ProviderError("this job has no cancel URL")
        resp = request_with_retry(self.client, "PUT", url, headers=self._headers())
        return {"cancelled": resp.status_code < 300, "response": resp.text[:200]}
