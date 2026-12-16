"""Self-contained demo: generate sample clips, build a recipe, render and export.

Proves the editing pipeline end to end without touching real footage.
"""

from __future__ import annotations

from pathlib import Path

from .config import require_tool
from .edit.export_otio import export_project
from .edit.recipe import AudioClip, Brief, EditRecipe, TextLayer, Transition, VideoClip, VisualTreatment
from .edit.render_ffmpeg import render
from .probe import run

SAMPLES = [
    # name, lavfi video source, size, tone frequency (stands in for dialogue/ambience)
    ("clip_a_landscape", "testsrc2=size=1920x1080:rate=30", 440),
    ("clip_b_landscape", "smptehdbars=size=1920x1080:rate=30", 0),
    ("clip_c_portrait", "testsrc2=size=1080x1920:rate=30", 660),
    ("clip_d_landscape", "gradients=size=1920x1080:rate=30:speed=0.05", 0),
]


def make_samples(dest: Path, seconds: float = 6.0) -> dict[str, Path]:
    ffmpeg = require_tool("ffmpeg")
    dest.mkdir(parents=True, exist_ok=True)
    out = {}
    for name, vsrc, freq in SAMPLES:
        p = dest / f"{name}.mp4"
        if not p.exists():
            cmd = [ffmpeg, "-v", "error", "-y", "-f", "lavfi", "-t", str(seconds), "-i", vsrc]
            if freq:
                cmd += ["-f", "lavfi", "-i", f"sine=frequency={freq}:duration={seconds}:sample_rate=48000",
                        "-c:a", "aac", "-shortest"]
            cmd += ["-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", str(p)]
            res = run(cmd, timeout=300)
            if res.returncode != 0:
                raise RuntimeError(res.stderr)
        out[name] = p
    music = dest / "music_bed.m4a"
    if not music.exists():
        # A simple chord pulse as a stand-in music bed.
        expr = "0.2*sin(2*PI*220*t)*(0.6+0.4*sin(2*PI*2*t))+0.15*sin(2*PI*277.18*t)+0.12*sin(2*PI*329.63*t)"
        res = run([ffmpeg, "-v", "error", "-y", "-f", "lavfi", "-i", f"aevalsrc={expr}:s=48000:d=30",
                   "-c:a", "aac", str(music)], timeout=120)
        if res.returncode != 0:
            raise RuntimeError(res.stderr)
    out["music"] = music
    return out


def demo_recipe(s: dict[str, Path]) -> EditRecipe:
    return EditRecipe(
        title="Content Studio Demo",
        brief=Brief(
            concept="Pipeline test: four clips, two transitions, music ducked under clip audio, captions.",
            hook="Fast title card over the first shot",
            structure=["hook", "build", "payoff"],
            tone="energetic", pacing="fast",
        ),
        clips=[
            VideoClip(source=str(s["clip_a_landscape"]), in_s=0.5, out_s=3.5, why="opening hook"),
            VideoClip(source=str(s["clip_b_landscape"]), in_s=1.0, out_s=3.0,
                      transition_in=Transition(kind="dissolve", duration=0.5),
                      treatment=VisualTreatment(saturation=1.4, contrast=1.1)),
            VideoClip(source=str(s["clip_c_portrait"]), in_s=0.0, out_s=4.0,
                      treatment=VisualTreatment(speed=2.0), why="sped-up portrait shot"),
            VideoClip(source=str(s["clip_d_landscape"]), in_s=2.0, out_s=5.0, focus_x=0.3,
                      transition_in=Transition(kind="fade_black", duration=0.6), why="ending"),
        ],
        audio=[AudioClip(source=str(s["music"]), role="music", volume=0.8, fade_in=0.5, fade_out=1.0,
                         duck_under_dialogue=True, license="generated test tone (no restrictions)")],
        text=[
            TextLayer(text="CONTENT STUDIO", kind="title", position="center", start=0.0, end=2.0),
            TextLayer(text="This caption is burned into the render", kind="caption", start=2.2, end=4.6),
            TextLayer(text="and exported as an SRT for Resolve", kind="caption", start=4.8, end=7.0),
        ],
    )


def run_demo(work: Path, encoder: str = "auto") -> dict:
    samples = make_samples(work / "samples")
    recipe = demo_recipe(samples)
    renders = render(recipe, work / "renders", encoder=encoder)
    project = export_project(recipe, work / "project")
    return {
        "duration_s": round(recipe.duration, 2),
        "renders": [{"file": str(r.output), "format": r.spec.name, "encoder": r.encoder,
                     "seconds": round(r.seconds, 1)} for r in renders],
        "project_files": {k: str(v) for k, v in project.items()},
    }
