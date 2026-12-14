"""Job store + submit / poll / finalize orchestration (provider-agnostic)."""

from __future__ import annotations

import json
import re
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

import httpx

from . import media, pricing
from .config import Config
from .ledger import Ledger
from .providers import PollResult, ProviderError

PENDING = {"submitted", "queued", "running", "download_failed"}
FINAL = {"succeeded", "failed", "cancelled"}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def slugify(text: str, n: int = 30) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:n].strip("-")
    return s or "clip"


class JobStore:
    """Append-only JSONL; the latest line per job_id is the current state."""

    def __init__(self, path: Path):
        self.path = path

    def save(self, rec: dict[str, Any]) -> dict[str, Any]:
        rec["updated_at"] = _now()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec) + "\n")
        return rec

    def all(self) -> dict[str, dict[str, Any]]:
        out: dict[str, dict[str, Any]] = {}
        if not self.path.is_file():
            return out
        for line in self.path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                try:
                    rec = json.loads(line)
                except json.JSONDecodeError:
                    continue
                out[rec["job_id"]] = rec
        return out

    def get(self, job_id: str) -> dict[str, Any] | None:
        return self.all().get(job_id)

    def pending_estimate_usd(self, max_age_days: int = 3) -> float:
        """Estimated cost of submitted-but-unbilled jobs (so parallel submits can't bust the budget)."""
        cutoff = datetime.now(timezone.utc) - timedelta(days=max_age_days)
        total = 0.0
        for rec in self.all().values():
            if rec.get("status") in PENDING and datetime.fromisoformat(rec["created_at"]) >= cutoff:
                total += rec.get("estimate_usd", 0.0)
        return round(total, 4)


@dataclass
class Runtime:
    cfg: Config
    ledger: Ledger
    store: JobStore
    provider_factories: dict[str, Callable[[], Any]]
    sleep: Callable[[float], None] = time.sleep
    clock: Callable[[], float] = time.monotonic
    http: httpx.Client | None = None
    _providers: dict[str, Any] = field(default_factory=dict)

    def provider(self, name: str) -> Any:
        """Providers are built lazily so a missing key only breaks that provider."""
        if name not in self._providers:
            prov = self.provider_factories[name]()
            prov.key  # noqa: B018 - raises MissingKeyError early, naming the env var
            self._providers[name] = prov
        return self._providers[name]

    def month_committed(self) -> float:
        return round(self.ledger.month_total() + self.store.pending_estimate_usd(), 4)


def gate(rt: Runtime, estimate_usd: float, confirm: bool) -> dict[str, Any] | None:
    return pricing.apply_gates(
        estimate_usd,
        confirm=confirm,
        confirm_above_usd=rt.cfg.confirm_above_usd,
        monthly_budget_usd=rt.cfg.monthly_budget_usd,
        month_spent_usd=rt.month_committed(),
    )


@dataclass
class JobSpec:
    provider: str
    model: str
    prompt: str
    estimate: dict[str, Any]
    public_params: dict[str, Any]  # goes to the job store + sidecar (no secrets, no base64)
    build_submit: Callable[[Any], dict[str, Any]]  # called after gates pass; may upload files
    pricing_info: dict[str, Any]  # what finalize needs to compute the actual cost


# ----------------------------------------------------------------------------- run


def submit_job(rt: Runtime, spec: JobSpec, *, wait: bool, timeout_s: int) -> dict[str, Any]:
    prov = rt.provider(spec.provider)  # missing key -> clear error before anything is uploaded
    submit_params = spec.build_submit(prov)
    remote = prov.submit(submit_params)
    rec = {
        "job_id": uuid.uuid4().hex[:8],
        "provider": spec.provider,
        "model": spec.model,
        "status": "submitted",
        "remote": remote,
        "estimate_usd": spec.estimate["total_usd"],
        "estimate": spec.estimate,
        "prompt": spec.prompt,
        "params": spec.public_params,
        "pricing": spec.pricing_info,
        "slug": slugify(spec.prompt),
        "out_dir": str(rt.cfg.resolve_output_dir()),
        "date": datetime.now().strftime("%Y-%m-%d"),
        "created_at": _now(),
        "finalized": False,
    }
    rt.store.save(rec)
    return advance(rt, rec, wait=wait, timeout_s=timeout_s)


def advance(rt: Runtime, rec: dict[str, Any], *, wait: bool, timeout_s: float, force_poll: bool = False) -> dict[str, Any]:
    """Poll with backoff (5s rising to 20s) until done or timeout; never blocks past timeout_s."""
    if not wait and not force_poll:
        return result_dict(rec)
    prov = rt.provider(rec["provider"])
    deadline = rt.clock() + timeout_s
    delay = 5.0
    while True:
        try:
            res = prov.poll(rec["remote"])
        except ProviderError as exc:
            return result_dict(rec, warning=f"status check failed ({exc}); use check_job to retry")
        try:
            rec = _apply(rt, rec, res)
        except (ProviderError, httpx.HTTPError, OSError) as exc:
            rec["status"] = "download_failed"
            rt.store.save(rec)
            return result_dict(rec, warning=f"generation finished but the download failed ({exc}); use check_job to retry")
        if rec["status"] in FINAL or not wait:
            return result_dict(rec)
        remaining = deadline - rt.clock()
        if remaining <= 0:
            return result_dict(rec)
        rt.sleep(min(delay, remaining))
        delay = min(delay * 1.6, 20.0)


def _apply(rt: Runtime, rec: dict[str, Any], res: PollResult) -> dict[str, Any]:
    if res.status == "succeeded":
        return finalize(rt, rec, res)
    if res.status != rec["status"] or res.error:
        rec["status"] = res.status
        if res.error:
            rec["error"] = res.error
        rt.store.save(rec)
    return rec


def download(rt: Runtime, url: str, dest: Path) -> None:
    client = rt.http or httpx.Client(timeout=120.0, follow_redirects=True)
    tmp = dest.with_suffix(".part")
    last: Exception | None = None
    for _ in range(3):
        try:
            with client.stream("GET", url) as resp:
                resp.raise_for_status()
                with tmp.open("wb") as fh:
                    for chunk in resp.iter_bytes():
                        fh.write(chunk)
            tmp.replace(dest)
            return
        except httpx.HTTPError as exc:
            last = exc
            rt.sleep(2.0)
    raise ProviderError(f"download failed: {last}")


def actual_cost(rec: dict[str, Any], res: PollResult, mp4: Path) -> tuple[float, str]:
    info = rec["pricing"]
    if rec["provider"] == "minimax" and res.usage:
        return pricing.h3_actual_cost(info["model"], info["resolution"], res.usage), "usage"
    if rec["provider"] == "longcat":
        try:
            secs = media.probe_media(mp4, "video").duration_s
            return round(secs * info["rate_usd_per_s"], 4), "probed duration"
        except media.MediaError:
            pass
    return rec["estimate_usd"], "estimate (actual unavailable)"


def finalize(rt: Runtime, rec: dict[str, Any], res: PollResult) -> dict[str, Any]:
    """Download the mp4, write the sidecar, append the ledger line. Idempotent."""
    if rec.get("finalized"):
        return rec
    folder = Path(rec["out_dir"]) / rec["date"]
    folder.mkdir(parents=True, exist_ok=True)
    mp4 = folder / f'{rec["provider"]}_{rec["slug"]}_{rec["job_id"]}.mp4'
    download(rt, res.video_url, mp4)
    actual, basis = actual_cost(rec, res, mp4)
    sidecar = mp4.with_suffix(".json")
    sidecar.write_text(
        json.dumps(
            {
                "job_id": rec["job_id"],
                "provider": rec["provider"],
                "model": rec["model"],
                "prompt": rec["prompt"],
                "params": rec["params"],
                "seed": res.seed,
                "estimated_usd": rec["estimate_usd"],
                "actual_usd": actual,
                "actual_cost_basis": basis,
                "usage": res.usage,
                "provider_task_id": rec["remote"].get("task_id"),
                "source_urls": {"output_video": res.video_url, **rec.get("params", {}).get("source_urls", {})},
                "created_at": rec["created_at"],
                "finished_at": _now(),
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    rt.ledger.append(
        provider=rec["provider"], model=rec["model"], estimated_usd=rec["estimate_usd"],
        actual_usd=actual, job_id=rec["job_id"],
    )
    rec.update(
        status="succeeded", finalized=True, output_path=str(mp4), sidecar_path=str(sidecar),
        actual_usd=actual, seed=res.seed, usage=res.usage,
    )
    return rt.store.save(rec)


def result_dict(rec: dict[str, Any], warning: str | None = None) -> dict[str, Any]:
    status = rec["status"]
    out: dict[str, Any] = {
        "ok": status != "failed",
        "job_id": rec["job_id"],
        "provider": rec["provider"],
        "model": rec["model"],
        "status": "running" if status in PENDING else status,
        "estimate_usd": rec["estimate_usd"],
    }
    if rec.get("finalized"):
        out.update(path=rec["output_path"], sidecar=rec["sidecar_path"], actual_usd=rec["actual_usd"], seed=rec.get("seed"))
        out["summary"] = f'Done: {rec["output_path"]} (est ${rec["estimate_usd"]:.2f}, actual ${rec["actual_usd"]:.2f}).'
    elif status == "failed":
        out["error"] = rec.get("error", "generation failed")
        out["summary"] = f'Job {rec["job_id"]} failed: {out["error"]} (not billed).'
    elif status == "cancelled":
        out["summary"] = f'Job {rec["job_id"]} was cancelled.'
    else:
        out["summary"] = f'Job {rec["job_id"]} is still {out["status"]}; call check_job with this job_id later.'
    if warning:
        out["warning"] = warning
    return out


def check_job(rt: Runtime, job_id: str) -> dict[str, Any]:
    rec = rt.store.get(job_id)
    if rec is None:
        return {"ok": False, "error": f"unknown job_id {job_id!r}", "summary": f"No job {job_id} in the job store."}
    if rec.get("finalized") or rec["status"] in ("failed", "cancelled"):
        return result_dict(rec)
    return advance(rt, rec, wait=False, timeout_s=0, force_poll=True)


def list_jobs(rt: Runtime, limit: int = 10, status: str | None = None, remote: bool = False) -> dict[str, Any]:
    recs = list(rt.store.all().values())[::-1]
    if status:
        recs = [r for r in recs if r["status"] == status or (status == "running" and r["status"] in PENDING)]
    rows = [
        {k: r.get(k) for k in ("job_id", "provider", "model", "status", "estimate_usd", "actual_usd", "output_path", "created_at")}
        | {"prompt": r["prompt"][:80]}
        for r in recs[:limit]
    ]
    out: dict[str, Any] = {"ok": True, "jobs": rows, "summary": f"{len(rows)} job(s) listed."}
    if remote:
        out["minimax_remote"] = rt.provider("minimax").list_remote(limit=limit, status=status)
    return out


def cancel_job(rt: Runtime, job_id: str) -> dict[str, Any]:
    rec = rt.store.get(job_id)
    if rec is None:
        return {"ok": False, "error": f"unknown job_id {job_id!r}", "summary": f"No job {job_id} in the job store."}
    if rec.get("finalized") or rec["status"] in ("failed", "cancelled"):
        return {"ok": False, "error": f'job is already {rec["status"]}', "summary": f'Job {job_id} is already {rec["status"]}; nothing to cancel.'}
    try:
        res = rt.provider(rec["provider"]).cancel(rec["remote"])
    except ProviderError as exc:
        return {"ok": False, "error": str(exc), "summary": f"Could not cancel {job_id}: {exc}"}
    if res.get("cancelled"):
        rec["status"] = "cancelled"
        rt.store.save(rec)
        return {"ok": True, "job_id": job_id, "status": "cancelled", "summary": f"Job {job_id} cancelled (queued jobs are not charged)."}
    return {"ok": False, "job_id": job_id, "error": "provider did not cancel the job", "detail": res,
            "summary": f"Job {job_id} could not be cancelled (only queued MiniMax tasks can be)."}
