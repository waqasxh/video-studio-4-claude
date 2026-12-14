"""ffprobe/ffmpeg helpers, reference-media validation, upload encoding helpers.

Source files are never modified: trims / re-encodes go to <output_dir>/.work/.
"""

from __future__ import annotations

import base64
import json
import mimetypes
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import pricing

MB = 1024 * 1024
MAX_VIDEO_BYTES = 50 * MB
MAX_IMAGE_BYTES = 30 * MB
MAX_AUDIO_BYTES = 15 * MB
MAX_BODY_BYTES_B64 = 60 * 1000 * 1000  # stay under the 64 MB request limit
VIDEO_EXT = {".mp4", ".mov"}
IMAGE_EXT = {".jpg", ".jpeg", ".png", ".webp", ".heic", ".heif"}
AUDIO_EXT = {".wav", ".mp3"}
OK_VCODEC = {"h264", "hevc"}
OK_ACODEC = {"aac", "mp3"}


class MediaError(RuntimeError):
    pass


def check_tools() -> None:
    missing = [t for t in ("ffmpeg", "ffprobe") if shutil.which(t) is None]
    if missing:
        raise MediaError(
            f"{' and '.join(missing)} not found on PATH. Install ffmpeg (https://ffmpeg.org/download.html) "
            "and make sure ffmpeg and ffprobe are on PATH."
        )


def is_remote(ref: str) -> bool:
    return ref.startswith(("http://", "https://", "mm_file://", "data:"))


def ffprobe(path: Path) -> dict[str, Any]:
    check_tools()
    proc = subprocess.run(
        ["ffprobe", "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path)],
        capture_output=True, text=True,
    )
    if proc.returncode != 0:
        raise MediaError(f"ffprobe could not read {path.name}: {proc.stderr.strip()[:300]}")
    return json.loads(proc.stdout or "{}")


def _fps(rate: str | None) -> float:
    if not rate or rate == "0/0":
        return 0.0
    n, _, d = rate.partition("/")
    try:
        return float(n) / float(d or 1)
    except (ValueError, ZeroDivisionError):
        return 0.0


@dataclass
class MediaInfo:
    path: str
    kind: str  # video | image | audio
    size_bytes: int
    duration_s: float = 0.0
    width: int = 0
    height: int = 0
    fps: float = 0.0
    container: str = ""
    vcodec: str = ""
    acodec: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {k: (round(v, 3) if isinstance(v, float) else v) for k, v in self.__dict__.items()}


def probe_media(path: Path, kind: str) -> MediaInfo:
    if not path.is_file():
        raise MediaError(f"file not found: {path}")
    data = ffprobe(path)
    info = MediaInfo(str(path), kind, path.stat().st_size)
    info.container = path.suffix.lower().lstrip(".")
    info.duration_s = float(data.get("format", {}).get("duration") or 0)
    for st in data.get("streams", []):
        if st.get("codec_type") == "video" and not info.vcodec:
            info.vcodec = st.get("codec_name", "")
            info.width, info.height = int(st.get("width", 0)), int(st.get("height", 0))
            info.fps = _fps(st.get("avg_frame_rate")) or _fps(st.get("r_frame_rate"))
            info.duration_s = float(st.get("duration") or info.duration_s or 0)
        elif st.get("codec_type") == "audio" and not info.acodec:
            info.acodec = st.get("codec_name", "")
    return info


# ----------------------------------------------------------------------------- reference planning


@dataclass
class ClipPlan:
    info: MediaInfo
    start_s: float | None = None
    end_s: float | None = None
    effective_s: float = 0.0
    reencode_reasons: list[str] = field(default_factory=list)
    trim: bool = False

    @property
    def needs_work(self) -> bool:
        return self.trim or bool(self.reencode_reasons)


def plan_video(info: MediaInfo, start_s: float | None = None, end_s: float | None = None) -> ClipPlan:
    """Validate one reference clip and decide whether trim/re-encode is needed (no files written)."""
    p = ClipPlan(info, start_s, end_s)
    name = Path(info.path).name
    s = max(0.0, start_s or 0.0)
    e = min(end_s, info.duration_s) if end_s else info.duration_s
    if e <= s:
        raise MediaError(f"{name}: trim range is empty (start_s={s}, end_s={e})")
    p.effective_s = e - s
    p.trim = bool(start_s or end_s) and p.effective_s < info.duration_s - 0.05
    if p.effective_s > pricing.H3_MAX_REF_SECONDS:
        raise MediaError(
            f"{name} is {p.effective_s:.1f}s; reference clips must be 2-15s. "
            "Pick the part to use and pass trim={start_s, end_s} (ask the user which part)."
        )
    if p.effective_s < 2:
        raise MediaError(f"{name} is {p.effective_s:.1f}s; reference clips must be at least 2s.")
    w, h = info.width, info.height
    if not w or not h:
        raise MediaError(f"{name} has no video stream.")
    if not (256 <= w <= 5760 and 256 <= h <= 5760):
        raise MediaError(f"{name} is {w}x{h}; sides must be 256-5760 px.")
    if not (0.4 <= w / h <= 2.5):
        raise MediaError(f"{name} has aspect ratio {w / h:.2f}; it must be between 0.4 and 2.5.")
    if f".{info.container}" not in VIDEO_EXT:
        p.reencode_reasons.append(f"container .{info.container} -> mp4")
    if info.vcodec not in OK_VCODEC:
        p.reencode_reasons.append(f"video codec {info.vcodec or '?'} -> h264")
    if info.acodec and info.acodec not in OK_ACODEC:
        p.reencode_reasons.append(f"audio codec {info.acodec} -> aac")
    if not (23.976 <= info.fps <= 60):
        p.reencode_reasons.append(f"frame rate {info.fps:.2f} -> 30")
    if info.size_bytes > MAX_VIDEO_BYTES and not p.trim:
        p.reencode_reasons.append(f"size {info.size_bytes / MB:.0f} MB > 50 MB -> smaller encode")
    return p


def check_reference_set(plans: list[ClipPlan]) -> float:
    total = sum(p.effective_s for p in plans)
    if total > pricing.H3_MAX_REF_SECONDS + 1e-6:
        raise MediaError(
            f"reference clips total {total:.1f}s; the maximum is {pricing.H3_MAX_REF_SECONDS}s combined. "
            "Trim the clips (ask the user which parts to keep)."
        )
    return total


def check_image(info: MediaInfo) -> None:
    name = Path(info.path).name
    if f".{info.container}" not in IMAGE_EXT:
        raise MediaError(f"{name}: image must be one of {', '.join(sorted(IMAGE_EXT))}")
    if info.size_bytes > MAX_IMAGE_BYTES:
        raise MediaError(f"{name} is {info.size_bytes / MB:.0f} MB; images must be 30 MB or less.")
    w, h = info.width, info.height
    if w and h:
        if not (256 <= w <= 5760 and 256 <= h <= 5760):
            raise MediaError(f"{name} is {w}x{h}; sides must be 256-5760 px.")
        if not (0.4 <= w / h <= 2.5):
            raise MediaError(f"{name} has aspect ratio {w / h:.2f}; it must be between 0.4 and 2.5.")


def check_audio(info: MediaInfo) -> None:
    name = Path(info.path).name
    if f".{info.container}" not in AUDIO_EXT:
        raise MediaError(f"{name}: reference audio must be .wav or .mp3")
    if info.size_bytes > MAX_AUDIO_BYTES:
        raise MediaError(f"{name} is {info.size_bytes / MB:.0f} MB; audio must be 15 MB or less.")
    if not (2 <= info.duration_s <= 15):
        raise MediaError(f"{name} is {info.duration_s:.1f}s; reference audio must be 2-15s.")


# ----------------------------------------------------------------------------- ffmpeg work


def materialize_video(plan: ClipPlan, work_dir: Path) -> Path:
    """Apply trim / re-encode into work_dir. Returns the path to upload (original if no work needed)."""
    if not plan.needs_work:
        return Path(plan.info.path)
    check_tools()
    src = Path(plan.info.path)
    work_dir.mkdir(parents=True, exist_ok=True)
    out = work_dir / f"{src.stem}_prep.mp4"
    base = ["ffmpeg", "-y", "-v", "error"]
    if plan.start_s:
        base += ["-ss", f"{plan.start_s}"]
    base += ["-i", str(src)]
    if plan.end_s:
        base += ["-t", f"{plan.effective_s:.3f}"]
    for crf, scale in ((23, None), (28, 1280)):
        cmd = list(base) + ["-c:v", "libx264", "-preset", "medium", "-crf", str(crf), "-pix_fmt", "yuv420p"]
        if not (23.976 <= plan.info.fps <= 60):
            cmd += ["-r", "30"]
        if scale:
            cmd += ["-vf", f"scale='min({scale},iw)':-2"]
        cmd += ["-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart", str(out)]
        proc = subprocess.run(cmd, capture_output=True, text=True)
        if proc.returncode != 0:
            raise MediaError(f"ffmpeg failed on {src.name}: {proc.stderr.strip()[:300]}")
        if out.stat().st_size <= MAX_VIDEO_BYTES:
            return out
    raise MediaError(f"{src.name} is still over 50 MB after re-encoding; trim it to a shorter clip.")


# ----------------------------------------------------------------------------- encoding


def data_uri(path: Path) -> str:
    mime = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    if path.suffix.lower() in (".heic", ".heif"):
        mime = "image/" + path.suffix.lower().lstrip(".")
    if path.suffix.lower() == ".mp3":
        mime = "audio/mp3"
    b64 = base64.b64encode(path.read_bytes()).decode("ascii")
    return f"data:{mime};base64,{b64}"


def b64_size(path: Path) -> int:
    return (path.stat().st_size * 4) // 3 + 64
