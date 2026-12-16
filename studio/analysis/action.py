"""Action mode: find the most energetic visual moments in clips without speech.

One FFmpeg pass per clip (at 10 fps, 320 px wide, so it is fast) measures:
  * motion: frame-to-frame change (FFmpeg's scene score)
  * shot cuts: large spikes in that score
  * loudness: momentary loudness of the clip's own audio (wind, engines, yells)
Windows of a few seconds are then ranked across the whole shoot, and the top
ones get a small contact strip (start/middle/end frames) that Claude looks at
to judge what is actually happening before choosing.
"""

from __future__ import annotations

import re
import tempfile
from bisect import bisect_left
from pathlib import Path

from ..config import require_tool
from ..edit.render_ffmpeg import _esc_path
from ..probe import run

MODEL_ID = "ffmpeg-motion-loudness:v1"
ANALYSIS_FPS = 10
CUT_THRESHOLD = 0.35

_PTS = re.compile(r"pts_time:([0-9.]+)")
_SCENE = re.compile(r"lavfi\.scene_score=([0-9.]+)")
_LOUD = re.compile(r"lavfi\.r128\.M=(-?[0-9.]+|-inf)")


def _parse(text: str, value_re: re.Pattern) -> list[tuple[float, float]]:
    out, t = [], None
    for line in text.splitlines():
        m = _PTS.search(line)
        if m:
            t = float(m.group(1))
            continue
        v = value_re.search(line)
        if v and t is not None:
            val = v.group(1)
            out.append((t, -70.0 if val == "-inf" else float(val)))
    return out


def measure(path: Path, has_audio: bool) -> dict:
    """Per-second motion and loudness plus detected shot cuts for one clip."""
    with tempfile.TemporaryDirectory(prefix="cs_act_") as td:
        vf, af = Path(td) / "v.txt", Path(td) / "a.txt"
        graph = (f"[0:v]fps={ANALYSIS_FPS},scale=320:-2,select='gte(scene,0)',"
                 f"metadata=print:key=lavfi.scene_score:file={_esc_path(vf)}[vo]")
        maps = ["-map", "[vo]", "-f", "null", "-"]
        if has_audio:
            graph += f";[0:a]ebur128=metadata=1,ametadata=print:key=lavfi.r128.M:file={_esc_path(af)}[ao]"
            maps += ["-map", "[ao]", "-f", "null", "-"]
        res = run([require_tool("ffmpeg"), "-v", "error", "-i", str(path), "-filter_complex", graph] + maps,
                  timeout=3600)
        if res.returncode != 0:
            raise RuntimeError(res.stderr.strip()[-1500:] or "analysis failed")
        scene = _parse(vf.read_text(encoding="utf-8", errors="replace"), _SCENE) if vf.exists() else []
        loud = _parse(af.read_text(encoding="utf-8", errors="replace"), _LOUD) if af.exists() else []

    duration = max([t for t, _ in scene] + [t for t, _ in loud] + [0.0])
    secs = int(duration) + 1
    motion = [0.0] * secs
    counts = [0] * secs
    cuts = []
    for t, v in scene:
        i = min(int(t), secs - 1)
        if v >= CUT_THRESHOLD:
            cuts.append(round(t, 2))
            continue  # a cut is not motion
        motion[i] += v
        counts[i] += 1
    motion = [round(m / c, 4) if c else 0.0 for m, c in zip(motion, counts)]
    loudness = [-70.0] * secs
    for t, v in loud:
        i = min(int(t), secs - 1)
        loudness[i] = max(loudness[i], round(v, 1))
    return {"duration": round(duration, 2), "motion": motion, "loudness": loudness, "cuts": cuts}


def _percentiles(values: list[float]) -> list[float]:
    s = sorted(values)
    n = max(1, len(s) - 1)
    return [bisect_left(s, v) / n for v in values]


def rank_moments(clips: dict[int, dict], window: float = 3.0, per_clip: int = 3, top: int = 20,
                 motion_weight: float = 0.65) -> list[dict]:
    """Rank windows across all clips. clips maps media_id -> measure() result."""
    cands = []
    w = max(1, int(round(window)))
    for mid, m in clips.items():
        n = len(m["motion"])
        if n == 0:
            continue
        for start in range(0, max(1, n - w + 1)):
            seg_m = m["motion"][start:start + w]
            seg_l = m["loudness"][start:start + w]
            # avoid windows that straddle a hard cut inside the clip
            crosses_cut = any(start < c < start + w for c in m["cuts"])
            cands.append({"media_id": mid, "start": float(start), "end": float(min(start + w, m["duration"])),
                          "motion": sum(seg_m) / len(seg_m), "loudness": sum(seg_l) / len(seg_l),
                          "crosses_cut": crosses_cut})
    if not cands:
        return []
    pm = _percentiles([c["motion"] for c in cands])
    pl = _percentiles([c["loudness"] for c in cands])
    for c, a, b in zip(cands, pm, pl):
        c["score"] = round(motion_weight * a + (1 - motion_weight) * b - (0.15 if c["crosses_cut"] else 0), 4)
    cands.sort(key=lambda c: c["score"], reverse=True)

    picked, per = [], {}
    for c in cands:
        if per.get(c["media_id"], 0) >= per_clip:
            continue
        if any(p["media_id"] == c["media_id"] and abs(p["start"] - c["start"]) < window + 1 for p in picked):
            continue
        picked.append(c)
        per[c["media_id"]] = per.get(c["media_id"], 0) + 1
        if len(picked) >= top:
            break
    for c in picked:
        c["motion"] = round(c["motion"], 4)
        c["loudness"] = round(c["loudness"], 1)
    return picked


def contact_strip(path: Path, start: float, end: float, dest: Path, width: int = 320) -> Path:
    """Three frames (start, middle, end) side by side, for Claude to look at."""
    ffmpeg = require_tool("ffmpeg")
    dest.parent.mkdir(parents=True, exist_ok=True)
    times = [start + 0.1, (start + end) / 2, max(start, end - 0.1)]
    with tempfile.TemporaryDirectory(prefix="cs_strip_") as td:
        frames = []
        for k, t in enumerate(times):
            f = Path(td) / f"f{k}.jpg"
            res = run([ffmpeg, "-v", "error", "-y", "-ss", f"{t:.2f}", "-i", str(path), "-frames:v", "1",
                       "-vf", f"scale={width}:{width * 9 // 16}:force_original_aspect_ratio=decrease,"
                              f"pad={width}:{width * 9 // 16}:(ow-iw)/2:(oh-ih)/2", str(f)])
            if res.returncode == 0 and f.exists():
                frames.append(f)
        if not frames:
            raise RuntimeError("could not extract frames")
        cmd = [ffmpeg, "-v", "error", "-y"]
        for f in frames:
            cmd += ["-i", str(f)]
        stack = f"hstack=inputs={len(frames)}" if len(frames) > 1 else "null"
        res = run(cmd + ["-filter_complex", stack, "-q:v", "4", str(dest)])
        if res.returncode != 0:
            raise RuntimeError(res.stderr)
    return dest
