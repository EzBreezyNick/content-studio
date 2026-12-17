"""Action mode: find the most energetic visual moments in clips without speech.

One FFmpeg pass per clip (at 10 fps, 320 px wide, so it is fast) measures:
  * motion: frame-to-frame change (FFmpeg's scene score), and how jerky it is (shake)
  * shot cuts: large spikes in that score
  * sharpness (blurdetect) and brightness (signalstats)
  * loudness: momentary loudness of the clip's own audio (counts little)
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

MODEL_ID = "ffmpeg-motion-sharpness-loudness:v2"
ANALYSIS_FPS = 10
CUT_THRESHOLD = 0.35

_PTS = re.compile(r"pts_time:([0-9.]+)")
_KV = re.compile(r"lavfi\.([a-zA-Z0-9_.]+)=(-?[0-9.]+|-?inf|nan)")


def _frames(text: str) -> list[tuple[float, dict]]:
    """Parse FFmpeg metadata=print output into (time, {key: value}) per frame."""
    out: list[tuple[float, dict]] = []
    for line in text.splitlines():
        m = _PTS.search(line)
        if m:
            out.append((float(m.group(1)), {}))
            continue
        kv = _KV.search(line)
        if kv and out:
            v = kv.group(2)
            out[-1][1][kv.group(1)] = -70.0 if "inf" in v or v == "nan" else float(v)
    return out


def measure(path: Path, has_audio: bool) -> dict:
    """Per-second motion, steadiness, sharpness, brightness and loudness, plus shot cuts, for one clip."""
    with tempfile.TemporaryDirectory(prefix="cs_act_") as td:
        vf, af = Path(td) / "v.txt", Path(td) / "a.txt"
        graph = (f"[0:v]fps={ANALYSIS_FPS},scale=320:-2,select='gte(scene,0)',"
                 f"blurdetect=block_width=32:block_height=32,signalstats,"
                 f"metadata=print:file={_esc_path(vf)}[vo]")
        maps = ["-map", "[vo]", "-f", "null", "-"]
        if has_audio:
            graph += f";[0:a]ebur128=metadata=1,ametadata=print:key=lavfi.r128.M:file={_esc_path(af)}[ao]"
            maps += ["-map", "[ao]", "-f", "null", "-"]
        res = run([require_tool("ffmpeg"), "-v", "error", "-i", str(path), "-filter_complex", graph] + maps,
                  timeout=3600)
        if res.returncode != 0:
            raise RuntimeError(res.stderr.strip()[-1500:] or "analysis failed")
        vframes = _frames(vf.read_text(encoding="utf-8", errors="replace")) if vf.exists() else []
        aframes = _frames(af.read_text(encoding="utf-8", errors="replace")) if af.exists() else []

    duration = max([t for t, _ in vframes] + [t for t, _ in aframes] + [0.0])
    secs = int(duration) + 1
    buckets: list[dict] = [{"scene": [], "blur": [], "y": []} for _ in range(secs)]
    cuts = []
    for t, kv in vframes:
        i = min(int(t), secs - 1)
        sc = kv.get("scene_score", 0.0)
        if sc >= CUT_THRESHOLD:
            cuts.append(round(t, 2))
        else:
            buckets[i]["scene"].append(sc)
        if "blur" in kv:
            buckets[i]["blur"].append(kv["blur"])
        if "signalstats.YAVG" in kv:
            buckets[i]["y"].append(kv["signalstats.YAVG"])

    def mean(xs, default=0.0):
        return sum(xs) / len(xs) if xs else default

    motion, jitter, blur, bright = [], [], [], []
    for b in buckets:
        sc = b["scene"]
        m = mean(sc)
        motion.append(round(m, 4))
        # Shake: frame-to-frame change that jumps around, relative to the overall motion level.
        diffs = [abs(x - y) for x, y in zip(sc, sc[1:])]
        jitter.append(round(mean(diffs) / (m + 0.002), 3))
        blur.append(round(mean(b["blur"], 10.0), 3))
        bright.append(round(mean(b["y"], 0.0), 1))
    loudness = [-70.0] * secs
    for t, kv in aframes:
        i = min(int(t), secs - 1)
        loudness[i] = max(loudness[i], round(kv.get("r128.M", -70.0), 1))
    return {"duration": round(duration, 2), "motion": motion, "jitter": jitter, "blur": blur,
            "brightness": bright, "loudness": loudness, "cuts": cuts}


def _percentiles(values: list[float]) -> list[float]:
    s = sorted(values)
    n = max(1, len(s) - 1)
    return [bisect_left(s, v) / n for v in values]


WEIGHTS = {"sharp": 0.35, "steady": 0.25, "motion": 0.25, "loud": 0.15}


def rank_moments(clips: dict[int, dict], window: float = 3.0, per_clip: int = 1, top: int = 20) -> list[dict]:
    """Rank windows across all clips. clips maps media_id -> measure() result.

    Favors sharp, steady footage with real movement; penalizes shake, bad exposure and windows that
    straddle a cut. Loudness counts little (events are loud everywhere). This is a shortlist: Claude
    looks at the frames (view_moment) to judge what is actually in the shot.
    """
    cands = []
    w = max(1, int(round(window)))
    for mid, m in clips.items():
        n = len(m["motion"])
        if n == 0:
            continue
        for start in range(0, max(1, n - w + 1)):
            sl = slice(start, start + w)

            def avg(key, default=0.0):
                xs = m.get(key, [])[sl]
                return sum(xs) / len(xs) if xs else default

            y = avg("brightness", 120.0)
            cands.append({
                "media_id": mid, "start": float(start), "end": float(min(start + w, m["duration"])),
                "motion": avg("motion"), "jitter": avg("jitter"), "blur": avg("blur", 10.0),
                "brightness": y, "loudness": avg("loudness", -70.0),
                "crosses_cut": any(start < c < start + w for c in m["cuts"]),
                "bad_exposure": y < 35 or y > 215,
            })
    if not cands:
        return []
    p_motion = _percentiles([c["motion"] for c in cands])
    p_steady = _percentiles([-c["jitter"] for c in cands])
    p_sharp = _percentiles([-c["blur"] for c in cands])
    p_loud = _percentiles([c["loudness"] for c in cands])
    for c, pm, ps, psh, pl in zip(cands, p_motion, p_steady, p_sharp, p_loud):
        score = (WEIGHTS["sharp"] * psh + WEIGHTS["steady"] * ps + WEIGHTS["motion"] * pm + WEIGHTS["loud"] * pl)
        if c["crosses_cut"]:
            score -= 0.15
        if c["bad_exposure"]:
            score -= 0.25
        c["score"] = round(score, 4)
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
        for k in ("motion", "jitter", "blur", "brightness", "loudness"):
            c[k] = round(c[k], 3)
    return picked


def shoot_grid(items: list[tuple[str, Path, float]], dest: Path, cols: int = 5, tile_w: int = 256) -> Path:
    """One image with a labelled frame from each clip, so Claude can see a whole shoot at once.

    items: (label, path, time_seconds)."""
    ffmpeg = require_tool("ffmpeg")
    tile_h = tile_w * 9 // 16
    dest.parent.mkdir(parents=True, exist_ok=True)
    from ..config import default_font

    font = default_font()
    with tempfile.TemporaryDirectory(prefix="cs_grid_") as td:
        tiles = []
        for k, (label, path, t) in enumerate(items):
            f = Path(td) / f"t{k:03d}.jpg"
            lab = Path(td) / f"l{k:03d}.txt"
            lab.write_text(label, encoding="utf-8", newline="\n")
            draw = (f"drawtext=textfile={_esc_path(lab)}:fontsize=16:fontcolor=white:box=1:boxcolor=black@0.6:"
                    f"x=4:y=4" + (f":fontfile={_esc_path(font)}" if font else ""))
            vf = (f"scale={tile_w}:{tile_h}:force_original_aspect_ratio=decrease,"
                  f"pad={tile_w}:{tile_h}:(ow-iw)/2:(oh-ih)/2,{draw}")
            res = run([ffmpeg, "-v", "error", "-y", "-ss", f"{t:.2f}", "-i", str(path), "-frames:v", "1",
                       "-vf", vf, str(f)])
            if res.returncode == 0 and f.exists():
                tiles.append(f)
        if not tiles:
            raise RuntimeError("no frames extracted")
        while len(tiles) % cols:
            blank = Path(td) / f"blank{len(tiles)}.jpg"
            run([ffmpeg, "-v", "error", "-y", "-f", "lavfi", "-i", f"color=black:s={tile_w}x{tile_h}",
                 "-frames:v", "1", str(blank)])
            tiles.append(blank)
        rows = len(tiles) // cols
        cmd = [ffmpeg, "-v", "error", "-y"]
        for f in tiles:
            cmd += ["-i", str(f)]
        layout = "|".join(f"{(i % cols) * tile_w}_{(i // cols) * tile_h}" for i in range(len(tiles)))
        res = run(cmd + ["-filter_complex", f"xstack=inputs={len(tiles)}:layout={layout}", "-q:v", "5", str(dest)])
        if res.returncode != 0:
            raise RuntimeError(res.stderr)
    return dest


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
