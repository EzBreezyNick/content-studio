"""Read media metadata with ffprobe, fingerprint files, and make thumbnails.

All functions here read file contents, so callers must check availability
first (see storage.availability) to avoid downloading cloud-only files.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
from fractions import Fraction
from pathlib import Path

from .config import require_tool

VIDEO_EXTS = {".mp4", ".mov", ".m4v", ".mts", ".m2ts", ".avi", ".mkv", ".insv", ".lrv", ".360", ".webm", ".3gp"}
IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".heic", ".heif", ".dng", ".tif", ".tiff", ".webp"}
AUDIO_EXTS = {".wav", ".mp3", ".m4a", ".aac", ".flac", ".aif", ".aiff"}

_NO_WINDOW = 0x08000000 if os.name == "nt" else 0  # CREATE_NO_WINDOW


def media_type_for(path: Path) -> str | None:
    ext = path.suffix.lower()
    if ext in VIDEO_EXTS:
        return "video"
    if ext in IMAGE_EXTS:
        return "image"
    if ext in AUDIO_EXTS:
        return "audio"
    return None


def run(cmd: list[str], timeout: float = 120) -> subprocess.CompletedProcess:
    return subprocess.run(
        cmd, capture_output=True, text=True, timeout=timeout, creationflags=_NO_WINDOW,
        encoding="utf-8", errors="replace",
    )


def fingerprint(path: Path, size: int, chunk: int = 1 << 20) -> str:
    """Fast content fingerprint: size + first, middle and last 1 MiB.

    Good enough to spot duplicates across drives without reading whole
    multi-GB files. Verified copies use a full SHA-256 instead.
    """
    h = hashlib.blake2b(digest_size=16)
    h.update(str(size).encode())
    with open(path, "rb") as f:
        offsets = [0] if size <= 3 * chunk else [0, size // 2 - chunk // 2, size - chunk]
        for off in offsets:
            f.seek(off)
            h.update(f.read(chunk if size > 3 * chunk else size))
    return h.hexdigest()


def sha256(path: Path, bufsize: int = 8 << 20) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while block := f.read(bufsize):
            h.update(block)
    return h.hexdigest()


def _fps(rate: str | None) -> float | None:
    if not rate or rate in ("0/0", "0"):
        return None
    try:
        return round(float(Fraction(rate)), 3)
    except (ValueError, ZeroDivisionError):
        return None


def _camera(tags: dict, filename: str) -> str | None:
    make = tags.get("com.apple.quicktime.make") or tags.get("make")
    model = tags.get("com.apple.quicktime.model") or tags.get("model")
    if make or model:
        return " ".join(x for x in (make, model) if x)
    enc = (tags.get("encoder") or tags.get("handler_name") or "").lower()
    name = filename.upper()
    if "gopro" in enc or name.startswith(("GX", "GH", "GOPR", "GP")):
        return "GoPro"
    if "dji" in enc or name.startswith("DJI_"):
        return "DJI"
    if name.startswith("IMG_") and filename.lower().endswith(".mov"):
        return "iPhone"
    return None


def probe(path: Path) -> dict:
    """Return normalized metadata for a media file."""
    ffprobe = require_tool("ffprobe")
    res = run([ffprobe, "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path)])
    if res.returncode != 0:
        raise RuntimeError(res.stderr.strip() or "ffprobe failed")
    data = json.loads(res.stdout or "{}")
    fmt = data.get("format", {})
    streams = data.get("streams", [])
    v = next((s for s in streams if s.get("codec_type") == "video" and not s.get("disposition", {}).get("attached_pic")), None)
    a = next((s for s in streams if s.get("codec_type") == "audio"), None)
    tags = {k.lower(): val for k, val in (fmt.get("tags") or {}).items()}

    out: dict = {
        "duration_s": float(fmt["duration"]) if fmt.get("duration") else None,
        "video_codec": v.get("codec_name") if v else None,
        "audio_codec": a.get("codec_name") if a else None,
        "has_audio": 1 if a else 0,
        "recorded_at": tags.get("com.apple.quicktime.creationdate") or tags.get("creation_time"),
        "camera": _camera(tags, path.name),
        "width": None, "height": None, "fps": None, "rotation": 0, "orientation": None,
    }
    if v:
        w, h = v.get("width"), v.get("height")
        rot = 0
        for sd in v.get("side_data_list", []) or []:
            if "rotation" in sd:
                rot = int(sd["rotation"])
        rot = rot or int((v.get("tags") or {}).get("rotate", 0) or 0)
        if abs(rot) % 180 == 90 and w and h:
            w, h = h, w
        out.update(width=w, height=h, rotation=rot, fps=_fps(v.get("avg_frame_rate") or v.get("r_frame_rate")))
        if w and h:
            out["orientation"] = "portrait" if h > w else "landscape" if w > h else "square"
        if out["duration_s"] is None and v.get("duration"):
            out["duration_s"] = float(v["duration"])
    return out


def make_thumbnail(path: Path, dest: Path, duration: float | None, width: int = 480) -> Path:
    """Grab one representative frame (about 1/3 into the clip)."""
    ffmpeg = require_tool("ffmpeg")
    dest.parent.mkdir(parents=True, exist_ok=True)
    at = max(0.0, (duration or 0) / 3)
    cmd = [ffmpeg, "-v", "error", "-y", "-ss", f"{at:.3f}", "-i", str(path), "-frames:v", "1",
           "-vf", f"scale={width}:-2", "-q:v", "4", str(dest)]
    res = run(cmd)
    if res.returncode != 0 or not dest.exists():
        # Some files have no frame at 1/3 (very short); fall back to the first frame.
        res = run([ffmpeg, "-v", "error", "-y", "-i", str(path), "-frames:v", "1",
                   "-vf", f"scale={width}:-2", "-q:v", "4", str(dest)])
        if res.returncode != 0:
            raise RuntimeError(res.stderr.strip() or "thumbnail failed")
    return dest
