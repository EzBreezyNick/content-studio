"""Export an EditRecipe as an editable timeline for DaVinci Resolve.

DaVinci Resolve (free and Studio) imports OpenTimelineIO files with
File > Import > Timeline. We write, per output format:
  * <title>_<format>.otio  - video track V1 (clips + dissolves), title track
                             markers, audio A1 (clip audio), A2+ (music/SFX)
  * <title>.srt            - captions, importable as a subtitle track
  * <title>.recipe.json    - the canonical recipe, so the edit can be rebuilt

What does NOT carry over through OTIO (OTIO has no standard
representation for them): text styling, colour treatment, speed ramps, and ducking.
Those stay in the recipe and are applied by the FFmpeg render; in Resolve
they are listed as clip/marker metadata to apply by hand. A Resolve Studio
script bridge can apply them directly (future work).
"""

from __future__ import annotations

from pathlib import Path

import opentimelineio as otio

from .recipe import EditRecipe, OutputSpec, TextLayer

OTIO_TRANSITION = {
    "dissolve": otio.schema.TransitionTypes.SMPTE_Dissolve,
    "fade_black": otio.schema.TransitionTypes.SMPTE_Dissolve,
    "wipe_left": otio.schema.TransitionTypes.Custom,
    "slide_up": otio.schema.TransitionTypes.Custom,
    "zoom_in": otio.schema.TransitionTypes.Custom,
}


def _rt(seconds: float, rate: float) -> otio.opentime.RationalTime:
    return otio.opentime.RationalTime(round(seconds * rate), rate)


def _tr(start: float, dur: float, rate: float) -> otio.opentime.TimeRange:
    return otio.opentime.TimeRange(_rt(start, rate), _rt(dur, rate))


def _ref(path: str) -> otio.schema.ExternalReference:
    return otio.schema.ExternalReference(target_url=Path(path).resolve().as_uri())


def build_timeline(recipe: EditRecipe, spec: OutputSpec) -> otio.schema.Timeline:
    rate = spec.fps
    tl = otio.schema.Timeline(name=f"{recipe.title} ({spec.name})")
    tl.global_start_time = _rt(0, rate)
    tl.metadata["content_studio"] = {
        "output": spec.model_dump(),
        "brief": recipe.brief.model_dump(),
    }

    v1 = otio.schema.Track(name="V1", kind=otio.schema.TrackKind.Video)
    a1 = otio.schema.Track(name="A1", kind=otio.schema.TrackKind.Audio)

    # A dissolve of d seconds between A and B: A gives d/2 of its tail and B
    # d/2 of its head as handles, so the cut point sits mid-transition and the
    # total length matches the FFmpeg render.
    clips = recipe.clips
    for i, c in enumerate(clips):
        head = clips[i].transition_in.duration / 2 if i and c.transition_in.overlaps else 0.0
        tail = clips[i + 1].transition_in.duration / 2 if i + 1 < len(clips) and clips[i + 1].transition_in.overlaps else 0.0
        speed = c.treatment.speed
        src_start = c.in_s + head * speed
        src_dur = c.source_duration - (head + tail) * speed

        if head:
            t = c.transition_in
            for track in (v1, a1):
                track.append(otio.schema.Transition(
                    name=t.kind, transition_type=OTIO_TRANSITION[t.kind],
                    in_offset=_rt(head, rate), out_offset=_rt(head, rate),
                ))
        name = Path(c.source).name
        meta = {"content_studio": {
            "media_id": c.media_id, "why": c.why, "framing": c.framing,
            "focus": [c.focus_x, c.focus_y], "treatment": c.treatment.model_dump(), "clip_volume": c.clip_volume,
        }}
        vclip = otio.schema.Clip(name=name, media_reference=_ref(c.source),
                                 source_range=_tr(src_start, src_dur, rate), metadata=meta)
        if speed != 1.0:
            vclip.effects.append(otio.schema.LinearTimeWarp(time_scalar=speed))
        v1.append(vclip)
        aclip = otio.schema.Clip(name=name, media_reference=_ref(c.source),
                                 source_range=_tr(src_start, src_dur, rate))
        if speed != 1.0:
            aclip.effects.append(otio.schema.LinearTimeWarp(time_scalar=speed))
        a1.append(aclip)

    tracks = [v1, a1]
    total = recipe.duration
    for k, a in enumerate(recipe.audio, start=2):
        tr = otio.schema.Track(name=f"A{k} {a.role}", kind=otio.schema.TrackKind.Audio)
        if a.start > 0:
            tr.append(otio.schema.Gap(source_range=_tr(0, a.start, rate)))
        length = total - a.start if a.out_s is None else min(total - a.start, a.out_s - a.in_s)
        tr.append(otio.schema.Clip(
            name=Path(a.source).name, media_reference=_ref(a.source),
            source_range=_tr(a.in_s, length, rate),
            metadata={"content_studio": a.model_dump()},
        ))
        tracks.append(tr)

    # Titles/captions as markers on V1 so they are visible in Resolve's timeline.
    for layer in recipe.text:
        v1.markers.append(otio.schema.Marker(
            name=layer.text[:80], marked_range=_tr(layer.start, layer.end - layer.start, rate),
            color=otio.schema.MarkerColor.YELLOW if layer.kind == "title" else otio.schema.MarkerColor.BLUE,
            metadata={"content_studio": layer.model_dump()},
        ))

    tl.tracks.extend(tracks)
    return tl


def _srt_time(s: float) -> str:
    ms = int(round(s * 1000))
    h, ms = divmod(ms, 3_600_000)
    m, ms = divmod(ms, 60_000)
    sec, ms = divmod(ms, 1000)
    return f"{h:02}:{m:02}:{sec:02},{ms:03}"


def captions_srt(layers: list[TextLayer]) -> str:
    caps = sorted((t for t in layers if t.kind == "caption"), key=lambda t: t.start)
    blocks = [f"{i}\n{_srt_time(t.start)} --> {_srt_time(t.end)}\n{t.text}\n" for i, t in enumerate(caps, 1)]
    return "\n".join(blocks)


def export_project(recipe: EditRecipe, out_dir: Path) -> dict[str, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    safe = "".join(ch if ch.isalnum() or ch in "-_ " else "_" for ch in recipe.title).strip().replace(" ", "_") or "edit"
    files: dict[str, Path] = {}
    for spec in recipe.outputs:
        p = out_dir / f"{safe}_{spec.name}.otio"
        otio.adapters.write_to_file(build_timeline(recipe, spec), str(p))
        files[f"otio_{spec.name}"] = p
    srt = captions_srt(recipe.text)
    if srt:
        p = out_dir / f"{safe}.srt"
        p.write_text(srt, encoding="utf-8")
        files["captions_srt"] = p
    p = out_dir / f"{safe}.recipe.json"
    p.write_text(recipe.model_dump_json(indent=2), encoding="utf-8")
    files["recipe"] = p
    return files
