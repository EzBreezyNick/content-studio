# Content Studio

An AI-powered production system that turns a personal footage library into finished,
editable videos. This repository holds the foundation ("the bones"):

| Piece | What it does today |
|---|---|
| **Local agent** (`studio/api.py`) | Runs on your PC at `127.0.0.1:8765`. Never reachable from outside. |
| **Catalog** (`studio/db.py`) | SQLite database of every file, where it lives, and its metadata. Tags, people, trips etc. are relationships, not copies. |
| **Scanner** (`studio/scanner.py`) | Read-only. Catalogs folders, reads metadata with ffprobe, fingerprints duplicates, makes thumbnails. Detects Dropbox/iCloud cloud-only files and never downloads them. |
| **Edit recipe** (`studio/edit/recipe.py`) | Content Studio's own editor-independent description of an edit. The AI director will write these. |
| **Renderer** (`studio/edit/render_ffmpeg.py`) | Recipe to MP4 with FFmpeg: reframing for vertical/horizontal, transitions, colour, speed, captions/titles, music with ducking, loudness normalisation. Uses the RTX GPU (NVENC) when available. |
| **Resolve export** (`studio/edit/export_otio.py`) | Recipe to OpenTimelineIO timeline + SRT captions, for File → Import → Timeline in DaVinci Resolve. |
| **App** (`studio/ui/`) | Dashboard, Media Library, Edits & Drafts, Sources & Storage. |

## Install (Windows)

```powershell
git clone https://github.com/EzBreezyNick/content-studio "$HOME\Documents\ContentStudio"
cd "$HOME\Documents\ContentStudio"
powershell -ExecutionPolicy Bypass -File setup.ps1
```

Then open **Content Studio** from the desktop shortcut.

## Updating

```powershell
cd "$HOME\Documents\ContentStudio"; powershell -ExecutionPolicy Bypass -File update.ps1
```

## Connect Claude to the toolbox

`python -m studio mcp-config --export-dir "E:\Finished" --backup-dir "C:\Users\you\Dropbox\Finished"`
prints the entry to add to Claude Desktop's config (Settings → Developer → Edit Config).

## Commands

```
python -m studio                 # app window
python -m studio demo            # render the pipeline demo
python -m studio scan "D:\Footage"   # catalog a folder (read-only)
python -m studio render edit.recipe.json
python -m pytest                 # tests
```

Data (catalog, thumbnails, renders, projects) lives in `Documents\ContentStudio Data`.
Set `CONTENT_STUDIO_HOME` to move it, for example onto the X10 SSD.

## Safety rules built in

* Source folders are never written to: no moves, renames, deletes or overwrites.
* Cloud-only files are cataloged from metadata only. Their contents are never read, so no surprise downloads.
* Catalog rows are never deleted; files that disappear are flagged `missing`.
* Every edit version is kept, so any revision can be rolled back.
* Every filesystem action is written to `activity_log`.

See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for the design and the decisions behind it.
