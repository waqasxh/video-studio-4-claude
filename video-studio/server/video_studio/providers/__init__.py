"""Provider interface + shared HTTP retry helper.

A provider implements:
    submit(params) -> remote        (dict persisted in the job store; never holds secrets/base64)
    poll(remote)   -> PollResult
    cancel(remote) -> dict
so a future `longcat_local` provider can be added behind the same interface.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any

import httpx

SLEEP = time.sleep  # module-level so tests can patch it
TERMINAL = {"succeeded", "failed", "cancelled"}


class ProviderError(RuntimeError):
    """kind: validation | credit | auth | retry_exhausted | other"""

    def __init__(self, message: str, kind: str = "other", status: int | None = None):
        super().__init__(message)
        self.kind = kind
        self.status = status


@dataclass
class PollResult:
    status: str  # queued | running | succeeded | failed | cancelled
    video_url: str | None = None
    usage: dict[str, Any] = field(default_factory=dict)
    error: str | None = None
    seed: int | None = None
    raw: dict[str, Any] = field(default_factory=dict)

    @property
    def terminal(self) -> bool:
        return self.status in TERMINAL


def error_message(resp: httpx.Response) -> str:
    try:
        body = resp.json()
    except Exception:
        return resp.text[:300]
    if isinstance(body, dict):
        err = body.get("error")
        if isinstance(err, dict) and err.get("message"):
            return str(err["message"])
        if isinstance(err, str):
            return err
        detail = body.get("detail")
        if isinstance(detail, list):
            return "; ".join(str(d.get("msg", d)) if isinstance(d, dict) else str(d) for d in detail)[:400]
        if detail:
            return str(detail)[:400]
        base = body.get("base_resp")
        if isinstance(base, dict) and base.get("status_msg"):
            return str(base["status_msg"])
    return resp.text[:300]


def request_with_retry(client: httpx.Client, method: str, url: str, *, retries: int = 4, **kw: Any) -> httpx.Response:
    """429 / 5xx / network errors are retried with backoff; 402/400/422/401 raise ProviderError."""
    delay = 1.0
    for attempt in range(retries + 1):
        try:
            resp = client.request(method, url, **kw)
        except httpx.TransportError as exc:
            if attempt == retries:
                raise ProviderError(f"network error: {exc}", "retry_exhausted") from exc
            SLEEP(delay)
            delay = min(delay * 2, 16)
            continue
        status = resp.status_code
        if status == 429 or status >= 500:
            if attempt == retries:
                raise ProviderError(
                    f"HTTP {status} after {retries + 1} attempts: {error_message(resp)}", "retry_exhausted", status
                )
            retry_after = resp.headers.get("retry-after", "")
            SLEEP(min(float(retry_after), 30.0) if retry_after.isdigit() else delay)
            delay = min(delay * 2, 16)
            continue
        if status == 402:
            raise ProviderError(f"Out of credit (402): {error_message(resp)}", "credit", status)
        if status in (401, 403):
            raise ProviderError(f"Authentication failed ({status}): check your API key. {error_message(resp)}", "auth", status)
        if status in (400, 422):
            raise ProviderError(f"Validation error ({status}): {error_message(resp)}", "validation", status)
        if status >= 400:
            raise ProviderError(f"HTTP {status}: {error_message(resp)}", "other", status)
        return resp
    raise AssertionError("unreachable")
