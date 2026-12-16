# Architecture and decisions

## Shape of the system

```
 Footage folders (Dropbox, iCloud, X10, SD cards)       read-only
        │
        ▼
 Local agent (Python, FastAPI on 127.0.0.1) ── SQLite catalog ── thumbnail/proxy cache
        │                                   │
        │                                   └── analyses table (cached AI results, model + cost)
        ▼
 AI creative director (Claude)  ──writes──▶  Edit recipe (JSON, canonical)
                                                │
                       ┌────────────────────────┼─────────────────────────┐
                       ▼                        ▼                         ▼
               FFmpeg renderer           OTIO + SRT export         (later) Resolve Studio
               finished MP4s             editable Resolve timeline  script bridge
```

## Decisions so far

**Editing engine: DaVinci Resolve, with FFmpeg as the renderer.**
CapCut has no official automation API and encrypts its project files, so it can't be driven reliably.
Since Resolve 21.1 (Sept 2026), Python scripting is only in Resolve **Studio**. The free version can still
import timelines (OTIO, FCPXML, EDL), so:

* FFmpeg renders the finished MP4s directly from the recipe. This is deterministic, fast, and needs no editor open.
* The same recipe exports as an `.otio` timeline (plus `.srt` captions) for File → Import → Timeline in Resolve free.
* If the user buys Resolve Studio, a script bridge can build projects inside Resolve directly, including text, colour and
  audio settings that OTIO can't carry.

**What OTIO does not carry to Resolve:** text styling (titles/captions arrive as markers + SRT), colour treatment,
ducking. Speed changes are written as OTIO LinearTimeWarp effects, but whether Resolve applies them on import still
needs to be tested in Resolve. All of these are kept in the recipe and applied by the FFmpeg render.

**The recipe is the source of truth.** Every edit is a versioned JSON recipe in the catalog. Renders and Resolve
timelines are outputs that can be rebuilt at any time, even if the editing engine changes.

## AI model plan (not built yet)

| Job | Where it runs | Model |
|---|---|---|
| Creative director: story concepts, edit plans, revisions | Cloud | Claude (Opus for story/edit planning, Sonnet for routine passes, Haiku for cheap bulk tagging) via the Anthropic API |
| Looking at footage | Cloud, selective | Claude vision on sampled frames + transcript (Claude reads images, not video files) |
| Speech transcription | Local, RTX 4060 | faster-whisper |
| Scene/shot detection | Local | PySceneDetect |
| Visual search embeddings | Local, RTX 4060 | CLIP/SigLIP-family image embeddings |
| Face matching | Local, opt-in only | to be decided with privacy controls |

Rules: local first; only selected frames/audio go to the cloud; folders can be excluded from cloud AI
(`sources.allow_cloud_ai`); every analysis is cached by content fingerprint and model in `analyses` so unchanged
media is never paid for twice.

## Next stages

1. Run on the real PC; scan a Dropbox sample folder (cloud-only detection check).
2. Local analysis: transcription, scene detection, embeddings, cached in `analyses`.
3. AI director v1: Claude reads the catalog + analysis, proposes stories, writes a recipe, renders a first draft.
4. Review/feedback loop and creative profile.
