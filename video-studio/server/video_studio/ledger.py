"""Append-only spend ledger (JSONL): one line per finished paid call."""

from __future__ import annotations

import json
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


class Ledger:
    def __init__(self, path: Path):
        self.path = path

    def append(self, *, provider: str, model: str, estimated_usd: float, actual_usd: float, job_id: str,
               ts: datetime | None = None) -> dict[str, Any]:
        row = {
            "ts": (ts or datetime.now(timezone.utc)).isoformat(timespec="seconds"),
            "provider": provider,
            "model": model,
            "estimated_usd": round(estimated_usd, 4),
            "actual_usd": round(actual_usd, 4),
            "job_id": job_id,
        }
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row) + "\n")
        return row

    def rows(self) -> list[dict[str, Any]]:
        if not self.path.is_file():
            return []
        out = []
        for line in self.path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line:
                try:
                    out.append(json.loads(line))
                except json.JSONDecodeError:
                    continue  # tolerate a torn last line
        return out

    @staticmethod
    def _month(row: dict[str, Any]) -> str:
        return str(row["ts"])[:7]

    def month_total(self, month: str | None = None) -> float:
        month = month or datetime.now(timezone.utc).strftime("%Y-%m")
        return round(sum(r["actual_usd"] for r in self.rows() if self._month(r) == month), 4)

    def report(self, month: str | None = None) -> dict[str, Any]:
        month = month or datetime.now(timezone.utc).strftime("%Y-%m")
        by_provider: dict[str, float] = defaultdict(float)
        by_model: dict[str, float] = defaultdict(float)
        by_day: dict[str, float] = defaultdict(float)
        total = 0.0
        count = 0
        for r in self.rows():
            if self._month(r) != month:
                continue
            a = r["actual_usd"]
            by_provider[r["provider"]] += a
            by_model[f'{r["provider"]}/{r["model"]}'] += a
            by_day[str(r["ts"])[:10]] += a
            total += a
            count += 1
        rnd = lambda d: {k: round(v, 4) for k, v in sorted(d.items())}  # noqa: E731
        return {
            "month": month,
            "calls": count,
            "total_usd": round(total, 4),
            "by_provider": rnd(by_provider),
            "by_model": rnd(by_model),
            "by_day": rnd(by_day),
        }
