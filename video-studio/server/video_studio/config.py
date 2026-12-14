"""Configuration: ~/.video-studio/config.toml plus env vars."""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


def home_dir() -> Path:
    """State directory (config, job store, ledger). Override with VIDEO_STUDIO_HOME."""
    override = os.environ.get("VIDEO_STUDIO_HOME")
    return Path(override) if override else Path.home() / ".video-studio"


class MissingKeyError(RuntimeError):
    pass


@dataclass
class Config:
    output_dir: str = "./videos"
    confirm_above_usd: float = 0.50
    monthly_budget_usd: float = 120.00
    warn_at_budget_fraction: float = 0.8
    defaults: dict[str, dict[str, Any]] = field(
        default_factory=lambda: {
            "short": {"provider": "longcat", "aspect_ratio": "9:16", "duration_s": 5},
            "cooking": {
                "provider": "minimax",
                "model": "MiniMax-H3",
                "resolution": "768P",
                "generate_audio": False,
            },
        }
    )

    @property
    def jobs_path(self) -> Path:
        return home_dir() / "jobs.jsonl"

    @property
    def ledger_path(self) -> Path:
        return home_dir() / "ledger.jsonl"

    def resolve_output_dir(self) -> Path:
        p = Path(self.output_dir).expanduser()
        return p if p.is_absolute() else (Path.cwd() / p).resolve()


def load_config(path: Path | None = None) -> Config:
    path = path or home_dir() / "config.toml"
    cfg = Config()
    if not path.is_file():
        return cfg
    with path.open("rb") as fh:
        data = tomllib.load(fh)
    for key in ("output_dir", "confirm_above_usd", "monthly_budget_usd", "warn_at_budget_fraction"):
        if key in data:
            setattr(cfg, key, data[key])
    for section, values in (data.get("defaults") or {}).items():
        cfg.defaults.setdefault(section, {}).update(values)
    return cfg


def require_key(env_var: str) -> str:
    """Return the key or raise a clear error naming the env var (never echoes the value)."""
    val = os.environ.get(env_var, "").strip()
    # An unexpanded ${VAR} placeholder from .mcp.json means the var was not set.
    if not val or (val.startswith("${") and val.endswith("}")):
        raise MissingKeyError(
            f"{env_var} is not set. Set the {env_var} environment variable and restart Claude Code."
        )
    return val
