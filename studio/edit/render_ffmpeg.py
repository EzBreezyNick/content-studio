"""Render an EditRecipe to MP4 with FFmpeg.

Builds one filter graph per output format (vertical, horizontal...):
reframe each clip, apply its look, join clips with cuts or transitions, mix
clip audio with music/SFX (ducking music under speech), burn in text layers,
normalize loudness, encode H.264/AAC.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import tempfile
import textwrap
import time
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from ..config import default_font, require_tool
from ..probe import run
from .recipe import AudioClip, EditRecipe, OutputSpec, TextLayer, VideoClip

XFADE = {
    "dissolve": "fade",
    "fade_black": "fadeblack",
    "wipe_left": "wipeleft",
    "slide_up": "slideup",
    "zoom_in": "zoomin",
}


@dataclass
class RenderResult:
    output: Path
    spec: OutputSpec
    seconds: float
    encoder: str
    command: list[str]


@lru_cache(maxsize=256)
def _has_audio(path: str) -> bool:
    ffprobe = require_tool("ffprobe")
    res = run([ffprobe, "-v", "error", "-select_streams", "a", "-show_entries", "stream=index", "-of", "json", path])
    try:
        return bool(json.loads(res.stdout or "{}").get("streams"))
    except json.JSONDecodeError:
        return False


@lru_cache(maxsize=1)
def _ffmpeg_major() -> int:
    res = run([require_tool("ffmpeg"), "-hide_banner", "-version"])
    m = re.search(r"ffmpeg version (?:n)?(\d+)\.", res.stdout or "")
    return int(m.group(1)) if m else 0


def _filter_script_args(path: Path) -> list[str]:
    """FFmpeg 7.1+ reads option values from files with '-/opt'; 8+ removed -filter_complex_script."""
    if _ffmpeg_major() >= 7:
        return ["-/filter_complex", str(path)]
    return ["-filter_complex_script", str(path)]


@lru_cache(maxsize=1)
def _encoders() -> str:
    res = run([require_tool("ffmpeg"), "-hide_banner", "-encoders"])
    return res.stdout


def _esc_path(p: str | Path) -> str:
    """Escape a file path for use inside an FFmpeg filter option."""
    s = str(p).replace("\\", "/").replace(":", "\\:").replace("'", "\\'")
    return f"'{s}'"


def _video_chain(i: int, c: VideoClip, spec: OutputSpec) -> str:
    W, H = spec.width, spec.height
    t = c.treatment
    parts = [f"[{i}:v]"]
    f = []
    if t.speed != 1.0:
        f.append(f"setpts=PTS/{t.speed}")
    if c.framing == "fill":
        # scale to cover, then crop around the focus point
        f.append(f"scale={W}:{H}:force_original_aspect_ratio=increase")
        f.append(f"crop={W}:{H}:(iw-{W})*{c.focus_x}:(ih-{H})*{c.focus_y}")
    else:
        f.append(f"scale={W}:{H}:force_original_aspect_ratio=decrease")
        f.append(f"pad={W}:{H}:(ow-iw)/2:(oh-ih)/2:black")
    if (t.brightness, t.contrast, t.saturation) != (0.0, 1.0, 1.0):
        f.append(f"eq=brightness={t.brightness}:contrast={t.contrast}:saturation={t.saturation}")
    f += [f"fps={spec.fps}", "setsar=1", "format=yuv420p", f"trim=duration={c.duration:.3f}", "setpts=PTS-STARTPTS", "settb=AVTB"]
    parts.append(",".join(f))
    parts.append(f"[v{i}]")
    return "".join(parts)


def _atempo(speed: float) -> list[str]:
    out, s = [], speed
    while s > 2.0:
        out.append("atempo=2.0")
        s /= 2.0
    while s < 0.5:
        out.append("atempo=0.5")
        s /= 0.5
    out.append(f"atempo={s:.4f}")
    return out


def _audio_chain(i: int, c: VideoClip) -> str:
    if _has_audio(c.source) and c.clip_volume > 0:
        f = ["aresample=48000", "aformat=sample_fmts=fltp:channel_layouts=stereo"]
        if c.treatment.speed != 1.0:
            f += _atempo(c.treatment.speed)
        f += [f"volume={c.clip_volume}", f"atrim=duration={c.duration:.3f}", "asetpts=PTS-STARTPTS",
              f"apad=whole_dur={c.duration:.3f}"]
        return f"[{i}:a]{','.join(f)}[a{i}]"
    return f"anullsrc=r=48000:cl=stereo,atrim=duration={c.duration:.3f}[a{i}]"


def _join(recipe: EditRecipe) -> list[str]:
    """Chain clips pairwise with concat (cuts) or xfade/acrossfade (transitions)."""
    g: list[str] = []
    cur_v, cur_a, cur_len = "v0", "a0", recipe.clips[0].duration
    for i, c in enumerate(recipe.clips[1:], start=1):
        nv, na = f"jv{i}", f"ja{i}"
        t = c.transition_in
        if t.overlaps:
            off = cur_len - t.duration
            g.append(f"[{cur_v}][v{i}]xfade=transition={XFADE[t.kind]}:duration={t.duration:.3f}:offset={off:.3f}[{nv}]")
            g.append(f"[{cur_a}][a{i}]acrossfade=d={t.duration:.3f}:c1=tri:c2=tri[{na}]")
            cur_len += c.duration - t.duration
        else:
            g.append(f"[{cur_v}][{cur_a}][v{i}][a{i}]concat=n=2:v=1:a=1[{nv}][{na}]")
            cur_len += c.duration
        cur_v, cur_a = nv, na
    g.append(f"[{cur_v}]null[vbase]")
    g.append(f"[{cur_a}]anull[dialog]")
    return g


def _wrap(text: str, spec: OutputSpec, fontsize: int) -> str:
    max_chars = max(8, int(spec.width * 0.86 / (fontsize * 0.55)))
    return "\n".join(textwrap.wrap(text, width=max_chars)) or text


def _text_filters(layers: list[TextLayer], spec: OutputSpec, tmp: Path, font: str | None) -> list[str]:
    out = []
    base = min(spec.width, spec.height)
    for n, layer in enumerate(layers):
        scale = {"title": 0.085, "caption": 0.055, "label": 0.04}[layer.kind]
        fs = int(base * scale * layer.size)
        if layer.kind == "title":
            # Keep short titles on one line by shrinking them to fit the frame width.
            fs = min(fs, int(spec.width * 0.86 / (0.6 * max(1, len(layer.text)))))
            fs = max(fs, int(base * 0.045))
        tf = tmp / f"text{n}.txt"
        # newline="\n": on Windows the default would write CRLF, which drawtext draws as an extra gap.
        tf.write_text(_wrap(layer.text, spec, fs), encoding="utf-8", newline="\n")
        y = {
            "top": "h*0.12",
            "center": "(h-text_h)/2",
            "bottom": "h*0.78-text_h/2" if spec.height > spec.width else "h*0.86-text_h",
            "lower_third": "h*0.70",
        }[layer.position]
        opts = [
            f"textfile={_esc_path(tf)}", f"fontsize={fs}", f"fontcolor={layer.color}",
            "x=(w-text_w)/2", f"y={y}", "line_spacing=8",
            f"enable='between(t,{layer.start:.3f},{layer.end:.3f})'",
            "borderw=3", "bordercolor=black@0.6",
        ]
        if font:
            opts.insert(0, f"fontfile={_esc_path(font)}")
        if layer.box:
            opts += ["box=1", "boxcolor=black@0.35", f"boxborderw={max(6, fs // 4)}"]
        out.append("drawtext=" + ":".join(opts))
    return out


def _music_chain(idx: int, a: AudioClip, total: float, label: str) -> str:
    end = total - a.start
    if a.out_s is not None:
        end = min(end, a.out_s - a.in_s)
    f = ["aresample=48000", "aformat=sample_fmts=fltp:channel_layouts=stereo",
         f"atrim=start={a.in_s:.3f}:duration={end:.3f}", "asetpts=PTS-STARTPTS", f"volume={a.volume}"]
    if a.fade_in:
        f.append(f"afade=t=in:st=0:d={a.fade_in:.3f}")
    if a.fade_out:
        f.append(f"afade=t=out:st={max(0.0, end - a.fade_out):.3f}:d={a.fade_out:.3f}")
    if a.start > 0:
        ms = int(a.start * 1000)
        f.append(f"adelay={ms}|{ms}")
    return f"[{idx}:a]{','.join(f)}[{label}]"


def build_command(recipe: EditRecipe, spec: OutputSpec, output: Path, tmp: Path,
                  encoder: str = "libx264") -> list[str]:
    ffmpeg = require_tool("ffmpeg")
    total = recipe.duration
    cmd = [ffmpeg, "-hide_banner", "-y", "-v", "error"]
    for c in recipe.clips:
        # input-side seek is fast and frame-accurate when re-encoding
        cmd += ["-ss", f"{c.in_s:.3f}", "-t", f"{c.source_duration + 0.05:.3f}", "-i", c.source]
    audio_base = len(recipe.clips)
    for a in recipe.audio:
        cmd += ["-i", a.source]

    g: list[str] = []
    for i, c in enumerate(recipe.clips):
        g.append(_video_chain(i, c, spec))
        g.append(_audio_chain(i, c))
    g += _join(recipe)

    # Text layers
    font = default_font()
    texts = _text_filters(recipe.text, spec, tmp, font)
    g.append(f"[vbase]{','.join(texts)}[vout]" if texts else "[vbase]null[vout]")

    # Audio mix
    beds = [a for a in recipe.audio]
    if beds:
        g.append("[dialog]asplit=2[dlg][sc]" if any(a.duck_under_dialogue for a in beds) else "[dialog]anull[dlg]")
        mix_inputs = ["[dlg]"]
        ducked_used = False
        for k, a in enumerate(beds):
            lab = f"m{k}"
            g.append(_music_chain(audio_base + k, a, total, lab))
            if a.duck_under_dialogue and not ducked_used:
                g.append(f"[{lab}][sc]sidechaincompress=threshold=0.03:ratio=8:attack=15:release=350:makeup=1[{lab}d]")
                lab = f"{lab}d"
                ducked_used = True
            mix_inputs.append(f"[{lab}]")
        g.append(f"{''.join(mix_inputs)}amix=inputs={len(mix_inputs)}:duration=first:normalize=0[mix]")
    else:
        g.append("[dialog]anull[mix]")
    g.append(f"[mix]loudnorm=I={recipe.loudness_lufs}:TP=-1.5:LRA=11,aresample=48000,atrim=duration={total:.3f}[aout]")

    graph_file = tmp / f"graph_{spec.name}.txt"
    graph_file.write_text(";\n".join(g), encoding="utf-8")

    cmd += _filter_script_args(graph_file) + ["-map", "[vout]", "-map", "[aout]"]
    if encoder == "h264_nvenc":
        cmd += ["-c:v", "h264_nvenc", "-preset", "p5", "-rc", "vbr", "-cq", "21", "-b:v", "0"]
    else:
        cmd += ["-c:v", "libx264", "-preset", "medium", "-crf", "20"]
    cmd += ["-pix_fmt", "yuv420p", "-r", str(spec.fps), "-c:a", "aac", "-b:a", "192k", "-ar", "48000",
            "-t", f"{total:.3f}", "-movflags", "+faststart", str(output)]
    return cmd


def pick_encoder(preference: str = "auto") -> list[str]:
    if preference != "auto":
        return [preference]
    order = []
    if "h264_nvenc" in _encoders():
        order.append("h264_nvenc")  # RTX 4060: much faster
    order.append("libx264")
    return order


def render(recipe: EditRecipe, out_dir: Path, encoder: str = "auto",
           only: list[str] | None = None) -> list[RenderResult]:
    missing = [str(p) for p in recipe.sources() if not p.is_file()]
    if missing:
        raise FileNotFoundError("Source media not found: " + ", ".join(missing))
    out_dir.mkdir(parents=True, exist_ok=True)
    safe = "".join(ch if ch.isalnum() or ch in "-_ " else "_" for ch in recipe.title).strip().replace(" ", "_") or "edit"
    results = []
    with tempfile.TemporaryDirectory(prefix="cstudio_") as td:
        tmp = Path(td)
        for spec in recipe.outputs:
            if only and spec.name not in only:
                continue
            output = out_dir / f"{safe}_{spec.name}.mp4"
            last_err = ""
            for enc in pick_encoder(encoder):
                cmd = build_command(recipe, spec, output, tmp, encoder=enc)
                t0 = time.perf_counter()
                proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                                      creationflags=0x08000000 if shutil.os.name == "nt" else 0)
                if proc.returncode == 0 and output.exists():
                    results.append(RenderResult(output, spec, time.perf_counter() - t0, enc, cmd))
                    break
                last_err = proc.stderr[-3000:]
            else:
                raise RuntimeError(f"FFmpeg render failed for {spec.name}:\n{last_err}")
    return results
