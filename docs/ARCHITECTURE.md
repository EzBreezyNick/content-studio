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

## Direction (Dec 16, 2026)

Claude is the editor; DaVinci Resolve Studio is the workspace; Content Studio is Claude's toolbox.

```
 Claude Desktop / Claude Code
   ├── DaVinci Resolve Studio (built-in AI connection): builds real, trimmable timelines
   └── Content Studio toolbox (studio/mcp_server.py, local)
         library + shoots     search_media, library_status, shoot_status, get_shoot, free_up_shoot
         talk mode            transcribe_clip, talk_cut_list, recipe_from_cut_list
         action mode          find_action_moments, view_moment, view_clip
         edits                save_edit, render_edit (FFmpeg preview/final + .otio fallback)
```

* **Talk mode** (interviews, vlogs, to-camera): faster-whisper large-v3 on the RTX GPU gives word timestamps;
  a first-pass cut list removes filler, dead air, false starts and earlier takes (keeps the last); Claude reviews
  it for story and the user approves before anything is built.
* **Action mode** (riding, cars, travel): one fast FFmpeg pass per clip measures motion, shot cuts and loudness;
  windows are ranked across the shoot and Claude looks at contact strips before choosing. Energy is a shortlist,
  not the decision.
* **Shoots** live in Dropbox, usually online-only. `get_shoot` pins a folder (Windows "make available offline"),
  `free_up_shoot` releases it. Nothing is moved or deleted.
* **Finished videos** are copied to `CS_EXPORT_DIR` (the X10) and `CS_BACKUP_DIR` (e.g. Dropbox\Finished).
* All analysis is cached by content fingerprint + model, so a clip is never analysed twice.

Why faster-whisper instead of WhisperX: same Whisper models and word timestamps, but no PyTorch, so GPU support on
Windows is a pip install of the CUDA libraries rather than swapping torch builds.

## Models

| Job | Where | Model |
|---|---|---|
| Creative decisions, story, cut review | Claude (user's plan via Claude Desktop/Code) | Claude Opus/Sonnet |
| Looking at footage | Claude vision on contact strips (Claude reads images, not video) | same |
| Transcription | Local GPU | faster-whisper large-v3 (CPU fallback: small) |
| Motion / cuts / loudness | Local | FFmpeg filters |

## Next

1. Resolve Studio timeline builder (via Resolve's AI connection) for talk and action cuts.
2. Captions + hooks per account; content calendar (Google Sheet).
3. Visual search embeddings and sharpness/face scoring for better action picks.
4. Music: beat detection and cutting on the beat.
