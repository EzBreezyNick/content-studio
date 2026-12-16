"""The canonical edit recipe.

This is Content Studio's own description of an edit, independent of any
editing program. The AI creative director writes recipes; renderers
(FFmpeg today) and exporters (OpenTimelineIO for DaVinci Resolve today) read
them. If the editing engine changes, recipes stay valid and can be rebuilt.

Timeline model:
  * One primary video track: clips play back to back. A clip may start with a
    dissolve/fade from the previous clip, which overlaps the two (so the
    timeline is shorter than the sum of the clips by the transition length).
  * Any number of audio clips (music, sound effects, voiceover) placed at
    absolute timeline times, optionally ducked under the clips' own audio.
  * Text layers (titles, captions) placed at absolute timeline times.
"""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator

TransitionKind = Literal["cut", "dissolve", "fade_black", "wipe_left", "slide_up", "zoom_in"]


class Transition(BaseModel):
    kind: TransitionKind = "cut"
    duration: float = Field(0.0, ge=0, le=3)

    @property
    def overlaps(self) -> bool:
        return self.kind != "cut" and self.duration > 0


class VisualTreatment(BaseModel):
    """Simple color/look adjustments applied per clip."""

    brightness: float = Field(0.0, ge=-1, le=1)
    contrast: float = Field(1.0, ge=0, le=3)
    saturation: float = Field(1.0, ge=0, le=3)
    speed: float = Field(1.0, ge=0.25, le=4.0, description="playback speed; 2.0 = twice as fast")


class VideoClip(BaseModel):
    source: str = Field(description="absolute path to the original media file")
    media_id: int | None = Field(None, description="catalog id, when known")
    in_s: float = Field(ge=0, description="source in-point, seconds")
    out_s: float = Field(gt=0, description="source out-point, seconds")
    transition_in: Transition = Field(default_factory=Transition)
    focus_x: float = Field(0.5, ge=0, le=1, description="horizontal crop centre when reframing (0=left, 1=right)")
    focus_y: float = Field(0.5, ge=0, le=1)
    framing: Literal["fill", "fit"] = "fill"
    treatment: VisualTreatment = Field(default_factory=VisualTreatment)
    clip_volume: float = Field(1.0, ge=0, le=4)
    why: str | None = Field(None, description="creative reason this clip was chosen")

    @model_validator(mode="after")
    def _check_range(self):
        if self.out_s <= self.in_s:
            raise ValueError(f"out_s ({self.out_s}) must be after in_s ({self.in_s})")
        return self

    @property
    def source_duration(self) -> float:
        return self.out_s - self.in_s

    @property
    def duration(self) -> float:
        """Length on the timeline (after speed change)."""
        return self.source_duration / self.treatment.speed


class AudioClip(BaseModel):
    source: str
    role: Literal["music", "sfx", "voiceover", "ambience"] = "music"
    start: float = Field(0.0, ge=0, description="timeline position, seconds")
    in_s: float = Field(0.0, ge=0)
    out_s: float | None = Field(None, description="source out-point; None = until timeline ends")
    volume: float = Field(1.0, ge=0, le=4)
    fade_in: float = Field(0.0, ge=0)
    fade_out: float = Field(0.0, ge=0)
    duck_under_dialogue: bool = Field(False, description="lower this audio when the clips have speech")
    license: str | None = Field(None, description="where the audio came from and its license terms")


class TextLayer(BaseModel):
    text: str
    start: float = Field(ge=0)
    end: float = Field(gt=0)
    kind: Literal["title", "caption", "label"] = "caption"
    position: Literal["top", "center", "bottom", "lower_third"] = "bottom"
    size: float = Field(1.0, gt=0, le=4, description="relative size multiplier")
    color: str = "white"
    box: bool = True

    @model_validator(mode="after")
    def _check(self):
        if self.end <= self.start:
            raise ValueError("text end must be after start")
        return self


class OutputSpec(BaseModel):
    name: str
    width: int
    height: int
    fps: float = 30.0

    @property
    def aspect_label(self) -> str:
        return "vertical" if self.height > self.width else "horizontal" if self.width > self.height else "square"


VERTICAL_1080 = OutputSpec(name="vertical", width=1080, height=1920)
HORIZONTAL_1080 = OutputSpec(name="horizontal", width=1920, height=1080)


class Brief(BaseModel):
    """The creative intent behind the edit (filled in by the AI director)."""

    concept: str | None = None
    hook: str | None = None
    audience_experience: str | None = None
    structure: list[str] = Field(default_factory=list)
    tone: str | None = None
    pacing: str | None = None
    music_direction: str | None = None


class EditRecipe(BaseModel):
    schema_version: int = 1
    title: str
    brief: Brief = Field(default_factory=Brief)
    clips: list[VideoClip]
    audio: list[AudioClip] = Field(default_factory=list)
    text: list[TextLayer] = Field(default_factory=list)
    outputs: list[OutputSpec] = Field(default_factory=lambda: [VERTICAL_1080, HORIZONTAL_1080])
    loudness_lufs: float = Field(-14.0, description="target integrated loudness for the final mix")

    @field_validator("clips")
    @classmethod
    def _non_empty(cls, v):
        if not v:
            raise ValueError("an edit needs at least one clip")
        return v

    @model_validator(mode="after")
    def _check_transitions(self):
        if self.clips[0].transition_in.overlaps:
            # The first clip has nothing to transition from.
            self.clips[0].transition_in = Transition(kind="cut")
        for prev, cur in zip(self.clips, self.clips[1:]):
            t = cur.transition_in
            if t.overlaps and t.duration >= min(prev.duration, cur.duration):
                raise ValueError(
                    f"transition of {t.duration}s is longer than a neighbouring clip ({cur.source})"
                )
        return self

    def timeline(self) -> list[tuple[VideoClip, float, float]]:
        """(clip, timeline_start, timeline_end) for each clip, accounting for overlaps."""
        out, t = [], 0.0
        for i, c in enumerate(self.clips):
            if i and c.transition_in.overlaps:
                t -= c.transition_in.duration
            out.append((c, t, t + c.duration))
            t += c.duration
        return out

    @property
    def duration(self) -> float:
        return self.timeline()[-1][2]

    def sources(self) -> list[Path]:
        paths = {Path(c.source) for c in self.clips} | {Path(a.source) for a in self.audio}
        return sorted(paths)
