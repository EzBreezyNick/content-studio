"""Content Studio tools for Claude (MCP server, stdio).

Claude Desktop / Claude Code start this with `python -m studio.mcp_server`.
Alongside DaVinci Resolve Studio's own AI connection, it gives Claude:
your footage library, shoot download control, transcripts and talk-mode cut
lists, action-mode moment finding, frames to look at, and edit rendering.

Everything heavy runs locally (GPU when available) and is cached, so Claude
only reads compact results.
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
from pathlib import Path

try:  # MCP Python SDK 2.x
    from mcp.server.mcpserver import Image, MCPServer as FastMCP
except ImportError:  # 1.x
    from mcp.server.fastmcp import FastMCP, Image

from . import db, projects, scanner, shoots, storage
from .analysis import action, cache, talk
from .config import get_settings
from .edit.recipe import Brief, EditRecipe, OutputSpec, TextLayer, Transition, VideoClip

mcp = FastMCP("content-studio", instructions=(
    "Content Studio is Breezy's footage library and editing toolbox. Raw shoots live in Dropbox "
    "(often online-only: use shoot_status/get_shoot before analysing). Finished videos go to the X10 drive. "
    "Talk mode (speech): transcribe_clip -> talk_cut_list -> review for story -> show the cut list for approval. "
    "Action mode (riding, cars, travel): view_shoot -> find_action_moments -> view_moment to look -> choose. "
    "Build the edit in DaVinci Resolve Studio when its tools are available; otherwise save_edit + render_edit. "
    "Never move, rename or delete source footage."
))

_settings = get_settings()


def _conn() -> sqlite3.Connection:
    return db.connect(_settings.db_path)


def _media(conn, media_id: int):
    row = conn.execute("SELECT * FROM media_files WHERE id=?", (media_id,)).fetchone()
    if not row:
        raise ValueError(f"No clip with id {media_id}")
    if row["availability"] == storage.CLOUD_ONLY:
        # the file may have been downloaded since the last scan
        if storage.availability(Path(row["path"])) == storage.CLOUD_ONLY:
            raise ValueError(f"{row['filename']} is online-only in Dropbox. Call get_shoot on its folder first.")
    return row


def _refresh(conn, folder: Path) -> None:
    """Re-scan the source containing this folder so newly downloaded files get probed."""
    src = conn.execute("SELECT id, path FROM sources").fetchall()
    for s in src:
        if str(folder).lower().startswith(s["path"].lower()):
            scanner.scan_source(conn, _settings, s["id"])
            return
    sid = scanner.add_source(conn, folder)
    scanner.scan_source(conn, _settings, sid)


# ---- library ------------------------------------------------------------------

@mcp.tool()
def library_status() -> str:
    """Overview: sources, file counts, hours of footage, cloud-only counts."""
    conn = _conn()
    rows = conn.execute(
        """SELECT s.id, s.label, s.path, s.kind, COUNT(m.id) files, SUM(m.media_type='video') videos,
           SUM(m.availability='cloud_only') cloud_only, ROUND(COALESCE(SUM(m.duration_s),0)/3600.0, 2) hours
           FROM sources s LEFT JOIN media_files m ON m.source_id=s.id AND m.missing=0 GROUP BY s.id"""
    ).fetchall()
    return json.dumps([dict(r) for r in rows], indent=1)


@mcp.tool()
def add_footage_folder(path: str, label: str | None = None, allow_cloud_ai: bool = True) -> str:
    """Add a folder (e.g. a Dropbox shoot folder) to the library and scan it. Read-only; never downloads."""
    conn = _conn()
    sid = scanner.add_source(conn, path, label, allow_cloud_ai=allow_cloud_ai)
    r = scanner.scan_source(conn, _settings, sid)
    return json.dumps({"source_id": sid, **r.__dict__})


@mcp.tool()
def search_media(query: str = "", folder: str = "", media_type: str = "video", orientation: str = "",
                 on_this_pc_only: bool = False, limit: int = 50) -> str:
    """Find clips by filename/folder text, folder path, type (video|image|audio) and orientation (landscape|portrait)."""
    conn = _conn()
    where, args = ["missing=0"], []
    if query:
        where.append("(filename LIKE ? OR rel_path LIKE ? OR camera LIKE ?)")
        args += [f"%{query}%"] * 3
    if folder:
        where.append("path LIKE ?")
        args.append(str(Path(folder)) + "%")
    if media_type:
        where.append("media_type=?")
        args.append(media_type)
    if orientation:
        where.append("orientation=?")
        args.append(orientation)
    if on_this_pc_only:
        where.append("availability!='cloud_only'")
    rows = conn.execute(
        f"""SELECT id, rel_path, duration_s, width, height, fps, orientation, camera, recorded_at, availability, has_audio
            FROM media_files WHERE {' AND '.join(where)}
            ORDER BY COALESCE(recorded_at, datetime(mtime,'unixepoch')), rel_path LIMIT ?""",
        args + [min(limit, 500)],
    ).fetchall()
    return json.dumps([dict(r) for r in rows], indent=1)


# ---- shoots (Dropbox download control) -------------------------------------------

@mcp.tool()
def shoot_status(folder: str) -> str:
    """How big a shoot folder is and how much of it still needs downloading. Downloads nothing."""
    return json.dumps(shoots.summary(Path(folder)))


@mcp.tool()
def get_shoot(folder: str) -> str:
    """Download a Dropbox shoot folder to this PC so it can be analysed and edited. Ask the user first
    if bytes_to_download from shoot_status is large. Returns when the files are local."""
    return json.dumps(shoots.get_shoot(Path(folder)))


@mcp.tool()
def free_up_shoot(folder: str) -> str:
    """Make a shoot folder online-only again to free disk space. The Dropbox copy is untouched."""
    return json.dumps(shoots.free_shoot(Path(folder)))


# ---- talk mode -----------------------------------------------------------------------

@mcp.tool()
def transcribe_clip(media_id: int) -> str:
    """Transcribe a clip's speech locally (GPU) with timestamps. Cached: free after the first run."""
    from .analysis import transcribe as tr

    conn = _conn()
    row = _media(conn, media_id)
    t = cache.cached(conn, media_id, "transcript", tr.model_id(), lambda: tr.transcribe(Path(row["path"])))
    header = f"{row['filename']} - {t['duration']:.1f}s, language {t['language']}, {len(t['words'])} words\n"
    return header + (tr.as_text(t) or "(no speech found)")


@mcp.tool()
def talk_cut_list(media_id: int) -> str:
    """First-pass cut list for a talking clip: removes filler, dead air, false starts and earlier takes
    (keeps the last take). Review it for story, adjust, then show it to the user for approval."""
    from .analysis import transcribe as tr

    conn = _conn()
    row = _media(conn, media_id)
    t = cache.cached(conn, media_id, "transcript", tr.model_id(), lambda: tr.transcribe(Path(row["path"])))
    return json.dumps({"media_id": media_id, "file": row["filename"], **talk.cut_list(t)}, indent=1)


# ---- action mode ---------------------------------------------------------------------

@mcp.tool()
def find_action_moments(folder: str = "", media_ids: list[int] | None = None, window_seconds: float = 3.0,
                        top: int = 20, per_clip: int = 1) -> str:
    """Shortlist the best-looking moments across a shoot: sharp, steady, well exposed, with real movement.
    This cannot see WHAT is in the shot. Always look (view_shoot for the overview, view_moment for
    candidates) before choosing: an empty hall can score well, a great car close-up can score low."""
    conn = _conn()
    if folder and not media_ids:
        _refresh(conn, Path(folder))
        rows = conn.execute("SELECT id FROM media_files WHERE media_type='video' AND missing=0 AND path LIKE ?",
                            (str(Path(folder)) + "%",)).fetchall()
        media_ids = [r["id"] for r in rows]
    if not media_ids:
        return "No clips found. Pass a folder or media_ids."
    measured, skipped = {}, []
    for mid in media_ids:
        try:
            row = _media(conn, mid)
        except ValueError as e:
            skipped.append(str(e))
            continue
        measured[mid] = cache.cached(conn, mid, "action", action.MODEL_ID,
                                     lambda r=row: action.measure(Path(r["path"]), bool(r["has_audio"])))
    moments = action.rank_moments(measured, window=window_seconds, per_clip=per_clip, top=top)
    names = {r["id"]: r["rel_path"] for r in conn.execute(
        f"SELECT id, rel_path FROM media_files WHERE id IN ({','.join('?' * len(measured)) or 'NULL'})",
        list(measured)).fetchall()}
    for m in moments:
        m["file"] = names.get(m["media_id"])
    return json.dumps({"analysed": len(measured), "skipped": skipped, "moments": moments}, indent=1)


@mcp.tool()
def view_moment(media_id: int, start: float, end: float) -> Image:
    """See three frames (start, middle, end) of a moment so you can judge what is happening."""
    conn = _conn()
    row = _media(conn, media_id)
    dest = _settings.home / "cache" / "strips" / f"{row['fingerprint']}_{start:.1f}_{end:.1f}.jpg"
    if not dest.exists():
        action.contact_strip(Path(row["path"]), start, end, dest)
    return Image(path=str(dest))


@mcp.tool()
def view_shoot(folder: str, max_clips: int = 30) -> Image:
    """See the whole shoot at once: one labelled frame (media id + file) from the middle of each clip.
    The cheapest way to know what a shoot contains before choosing moments."""
    conn = _conn()
    rows = conn.execute(
        """SELECT id, filename, path, duration_s, fingerprint, availability FROM media_files
           WHERE media_type='video' AND missing=0 AND path LIKE ? ORDER BY path LIMIT ?""",
        (str(Path(folder)) + "%", max_clips)).fetchall()
    items = [(f"#{r['id']} {r['filename']}", Path(r["path"]), (r["duration_s"] or 2) / 2) for r in rows
             if storage.availability(Path(r["path"])) != storage.CLOUD_ONLY]
    if not items:
        raise ValueError("No local clips in that folder. Scan it (add_footage_folder) and get_shoot first.")
    import hashlib
    key = hashlib.sha1("|".join(r["fingerprint"] or r["path"] for r in rows).encode()).hexdigest()[:12]
    dest = _settings.home / "cache" / "grids" / f"{key}.jpg"
    if not dest.exists():
        action.shoot_grid(items, dest)
    return Image(path=str(dest))


@mcp.tool()
def view_clip(media_id: int) -> Image:
    """See a quick overview strip of a whole clip (three frames across its length)."""
    conn = _conn()
    row = _media(conn, media_id)
    return view_moment(media_id, 0.0, float(row["duration_s"] or 1.0))


# ---- edits ---------------------------------------------------------------------------

@mcp.tool()
def recipe_from_cut_list(media_id: int, segments: list[dict], title: str, formats: str = "vertical,horizontal",
                         title_card: bool = False) -> str:
    """Turn an approved talk cut list ([{start,end}...] in source seconds) into an edit recipe JSON
    (one clip per segment, straight cuts). Save it with save_edit."""
    conn = _conn()
    row = _media(conn, media_id)
    outs = {"vertical": OutputSpec(name="vertical", width=1080, height=1920),
            "horizontal": OutputSpec(name="horizontal", width=1920, height=1080),
            "square": OutputSpec(name="square", width=1080, height=1080)}
    fps = float(row["fps"] or 30)
    clips = [VideoClip(source=row["path"], media_id=media_id, in_s=round(s["start"] * fps) / fps,
                       out_s=round(s["end"] * fps) / fps, transition_in=Transition(kind="cut"))
             for s in segments if s["end"] > s["start"]]
    text = [TextLayer(text=title, kind="title", position="center", start=0, end=2.0)] if title_card else []
    recipe = EditRecipe(title=title, clips=clips, text=text, brief=Brief(concept="talk-mode cut"),
                        outputs=[outs[f.strip()] for f in formats.split(",") if f.strip() in outs])
    for o in recipe.outputs:
        o.fps = fps
    return recipe.model_dump_json(indent=1)


@mcp.tool()
def save_edit(recipe_json: str, project_id: int | None = None, note: str = "") -> str:
    """Save an edit recipe (schema: EditRecipe) as a new project, or as a new version of project_id.
    Every version is kept so any change can be undone."""
    conn = _conn()
    recipe = EditRecipe.model_validate_json(recipe_json)
    if project_id:
        v = projects.revise(conn, project_id, recipe, note or "revision")
        return json.dumps({"project_id": project_id, "version": v, "duration_s": round(recipe.duration, 2)})
    pid = projects.create(conn, recipe, note or "initial")
    return json.dumps({"project_id": pid, "version": 1, "duration_s": round(recipe.duration, 2)})


@mcp.tool()
def render_edit(project_id: int) -> str:
    """Render the latest version to MP4 (GPU), export the Resolve timeline (.otio) and captions,
    and copy the finished MP4s to the export folder (X10) and backup folder if configured."""
    conn = _conn()
    out = projects.build(conn, _settings, project_id)
    copies = []
    for env in ("CS_EXPORT_DIR", "CS_BACKUP_DIR"):
        dest = os.environ.get(env)
        if dest and Path(dest).is_dir():
            for r in out["renders"]:
                target = Path(dest) / Path(r["file"]).name
                n = 2
                while target.exists():  # never overwrite an existing export
                    target = target.with_stem(f"{Path(r['file']).stem}_{n}")
                    n += 1
                shutil.copy2(r["file"], target)
                copies.append(str(target))
    out["copied_to"] = copies
    return json.dumps(out, indent=1)


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()
