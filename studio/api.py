"""Local agent HTTP API (binds to 127.0.0.1 only) + the app's UI."""

from __future__ import annotations

import sqlite3
import threading
import time
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import __version__, db, projects, scanner, storage
from .config import Settings, find_tool, get_settings
from .edit.recipe import EditRecipe

UI_DIR = Path(__file__).parent / "ui"


class SourceIn(BaseModel):
    path: str
    label: str | None = None
    allow_cloud_ai: bool = True


class Job:
    """One background job at a time (scan or render), with progress for the UI."""

    def __init__(self):
        self.lock = threading.Lock()
        self.state: dict = {"running": False}
        self.cancel = threading.Event()

    def start(self, kind: str, fn, *args):
        with self.lock:
            if self.state.get("running"):
                raise HTTPException(409, f"A {self.state['kind']} is already running")
            self.cancel.clear()
            self.state = {"running": True, "kind": kind, "started": time.time(), "detail": "", "result": None, "error": None}

        def runner():
            try:
                self.state["result"] = fn(*args)
            except Exception as e:  # surfaced in the UI
                self.state["error"] = str(e)
            finally:
                self.state["running"] = False
                self.state["finished"] = time.time()

        threading.Thread(target=runner, daemon=True).start()


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    conn = db.connect(settings.db_path)
    conn_lock = threading.Lock()
    job = Job()
    app = FastAPI(title="Content Studio", version=__version__)

    def worker_conn() -> sqlite3.Connection:
        return db.connect(settings.db_path)

    @app.get("/")
    def root():
        return RedirectResponse("/ui/index.html")

    app.mount("/ui", StaticFiles(directory=UI_DIR), name="ui")

    @app.get("/api/status")
    def status():
        with conn_lock:
            counts = conn.execute(
                """SELECT COUNT(*) total,
                   SUM(media_type='video') videos, SUM(media_type='image') images,
                   SUM(availability='cloud_only') cloud_only, COALESCE(SUM(size_bytes),0) bytes,
                   COALESCE(SUM(duration_s),0) seconds
                   FROM media_files WHERE missing=0"""
            ).fetchone()
            nsrc = conn.execute("SELECT COUNT(*) FROM sources").fetchone()[0]
        return {
            "version": __version__,
            "data_dir": str(settings.home),
            "disk": storage.disk_usage(settings.home),
            "tools": {"ffmpeg": find_tool("ffmpeg"), "ffprobe": find_tool("ffprobe")},
            "library": dict(counts) | {"sources": nsrc},
            "job": job.state,
        }

    # ---- sources & scanning -------------------------------------------------
    @app.get("/api/sources")
    def list_sources():
        with conn_lock:
            rows = conn.execute(
                """SELECT s.*, COUNT(m.id) files, SUM(m.availability='cloud_only') cloud_only,
                   (SELECT MAX(finished_at) FROM scan_runs r WHERE r.source_id=s.id) last_scan
                   FROM sources s LEFT JOIN media_files m ON m.source_id=s.id AND m.missing=0
                   GROUP BY s.id ORDER BY s.label"""
            ).fetchall()
        return [dict(r) for r in rows]

    @app.post("/api/sources")
    def add_source(body: SourceIn):
        try:
            with conn_lock:
                sid = scanner.add_source(conn, body.path, body.label, allow_cloud_ai=body.allow_cloud_ai)
        except ValueError as e:
            raise HTTPException(400, str(e))
        return {"id": sid}

    @app.post("/api/sources/{source_id}/scan")
    def scan(source_id: int):
        def do_scan():
            c = worker_conn()
            try:
                def progress(r, path):
                    job.state["detail"] = f"{r.seen} files ({r.cloud_only} cloud-only) - {path.name}"
                r = scanner.scan_source(c, settings, source_id, progress=progress, cancel=job.cancel)
                return r.__dict__
            finally:
                c.close()
        job.start("scan", do_scan)
        return job.state

    @app.post("/api/job/cancel")
    def cancel_job():
        job.cancel.set()
        return {"ok": True}

    @app.get("/api/job")
    def job_state():
        return job.state

    # ---- media --------------------------------------------------------------
    @app.get("/api/media")
    def media(q: str = "", media_type: str = "", availability: str = "", source_id: int = 0,
              orientation: str = "", sort: str = "recorded", limit: int = Query(100, le=500), offset: int = 0):
        where, args = ["missing=0"], []
        if q:
            where.append("(filename LIKE ? OR rel_path LIKE ? OR camera LIKE ?)")
            args += [f"%{q}%"] * 3
        for col, val in (("media_type", media_type), ("availability", availability), ("orientation", orientation)):
            if val:
                where.append(f"{col}=?")
                args.append(val)
        if source_id:
            where.append("source_id=?")
            args.append(source_id)
        order = {"recorded": "COALESCE(recorded_at, datetime(mtime,'unixepoch')) DESC",
                 "size": "size_bytes DESC", "name": "filename", "duration": "duration_s DESC"}.get(sort, "id DESC")
        sql = f"SELECT * FROM media_files WHERE {' AND '.join(where)} ORDER BY {order} LIMIT ? OFFSET ?"
        with conn_lock:
            rows = conn.execute(sql, args + [limit, offset]).fetchall()
            total = conn.execute(f"SELECT COUNT(*) FROM media_files WHERE {' AND '.join(where)}", args).fetchone()[0]
        return {"total": total, "items": [dict(r) for r in rows]}

    @app.get("/api/media/{media_id}/thumb")
    def thumb(media_id: int):
        with conn_lock:
            r = conn.execute("SELECT thumb_path FROM media_files WHERE id=?", (media_id,)).fetchone()
        if not r or not r["thumb_path"] or not Path(r["thumb_path"]).is_file():
            raise HTTPException(404)
        return FileResponse(r["thumb_path"], headers={"Cache-Control": "max-age=86400"})

    @app.get("/api/media/{media_id}/file")
    def media_file(media_id: int):
        """Stream an original for preview. Refuses cloud-only files so playback never triggers a download."""
        with conn_lock:
            r = conn.execute("SELECT path, availability FROM media_files WHERE id=?", (media_id,)).fetchone()
        if not r:
            raise HTTPException(404)
        if r["availability"] == storage.CLOUD_ONLY:
            raise HTTPException(409, "This file is cloud-only. Download it in Dropbox/iCloud first.")
        return FileResponse(r["path"])

    @app.get("/api/duplicates")
    def duplicates():
        with conn_lock:
            return scanner.duplicate_groups(conn)

    # ---- edit projects ------------------------------------------------------
    @app.get("/api/projects")
    def get_projects():
        with conn_lock:
            return projects.list_projects(conn)

    @app.post("/api/projects")
    def new_project(recipe: EditRecipe):
        with conn_lock:
            return {"id": projects.create(conn, recipe)}

    @app.get("/api/projects/{pid}/recipe")
    def get_recipe(pid: int, version: int | None = None):
        with conn_lock:
            try:
                return projects.load(conn, pid, version)
            except KeyError as e:
                raise HTTPException(404, str(e))

    @app.post("/api/projects/{pid}/build")
    def build(pid: int):
        def do_build():
            c = worker_conn()
            try:
                job.state["detail"] = "rendering"
                return projects.build(c, settings, pid)
            finally:
                c.close()
        job.start("render", do_build)
        return job.state

    @app.post("/api/demo")
    def demo():
        from .demo import demo_recipe, make_samples

        def do_demo():
            job.state["detail"] = "generating sample clips"
            samples = make_samples(settings.home / "demo_samples")
            c = worker_conn()
            try:
                pid = projects.create(c, demo_recipe(samples), note="pipeline demo")
                job.state["detail"] = "rendering vertical + horizontal"
                return {"project_id": pid} | projects.build(c, settings, pid)
            finally:
                c.close()
        job.start("demo", do_demo)
        return job.state

    @app.get("/api/output")
    def output_file(path: str):
        """Serve rendered files for in-app playback (only from the Content Studio data folder)."""
        p = Path(path)
        if not projects.is_inside(p, settings.home) or not p.is_file():
            raise HTTPException(404)
        return FileResponse(p)

    @app.post("/api/open-folder")
    def open_folder(path: str):
        import os
        import subprocess
        import sys
        p = Path(path)
        if not projects.is_inside(p, settings.home) or not p.exists():
            raise HTTPException(404)
        if sys.platform == "win32":
            os.startfile(p)  # noqa: S606 - opens Explorer on our own output folder
        else:
            subprocess.Popen(["xdg-open", str(p)])
        return {"ok": True}

    return app
