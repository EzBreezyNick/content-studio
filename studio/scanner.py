"""Read-only library scanner.

Guarantees:
  * Never moves, renames, deletes or writes inside a source folder.
  * Never reads the contents of a cloud-only file (which would download it).
    Those files are cataloged by name, size and date only, and flagged.
"""

from __future__ import annotations

import os
import sqlite3
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from . import db, storage
from .config import Settings
from .probe import fingerprint, make_thumbnail, media_type_for, probe

SKIP_DIRS = {"$recycle.bin", "system volume information", ".dropbox.cache", ".git", "node_modules", "__pycache__"}


@dataclass
class ScanResult:
    source_id: int
    seen: int = 0
    new: int = 0
    updated: int = 0
    cloud_only: int = 0
    errors: int = 0
    missing: int = 0
    error_samples: list[str] = field(default_factory=list)


def add_source(conn: sqlite3.Connection, path: str | Path, label: str | None = None,
               kind: str | None = None, allow_cloud_ai: bool = True) -> int:
    p = Path(path).expanduser().resolve()
    if not p.is_dir():
        raise ValueError(f"Not a folder: {p}")
    with db.transaction(conn):
        conn.execute(
            "INSERT INTO sources(path, label, kind, allow_cloud_ai) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(path) DO UPDATE SET label=excluded.label, kind=excluded.kind, allow_cloud_ai=excluded.allow_cloud_ai",
            (str(p), label or p.name, kind or storage.guess_source_kind(p), int(allow_cloud_ai)),
        )
        db.log(conn, "source.add", str(p))
    return conn.execute("SELECT id FROM sources WHERE path=?", (str(p),)).fetchone()["id"]


def iter_media(root: Path):
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d.lower() not in SKIP_DIRS and not d.startswith(".")]
        for name in filenames:
            if name.startswith((".", "~$")):
                continue
            p = Path(dirpath) / name
            mtype = media_type_for(p)
            if mtype:
                yield p, mtype


def scan_source(conn: sqlite3.Connection, settings: Settings, source_id: int,
                progress: Callable[[ScanResult, Path], None] | None = None,
                cancel: threading.Event | None = None) -> ScanResult:
    src = conn.execute("SELECT * FROM sources WHERE id=?", (source_id,)).fetchone()
    if not src:
        raise ValueError(f"Unknown source {source_id}")
    root = Path(src["path"])
    result = ScanResult(source_id=source_id)
    run_id = conn.execute("INSERT INTO scan_runs(source_id) VALUES (?)", (source_id,)).lastrowid
    conn.commit()

    seen_paths: set[str] = set()
    for path, mtype in iter_media(root):
        if cancel and cancel.is_set():
            break
        result.seen += 1
        spath = str(path)
        seen_paths.add(spath)
        try:
            _index_file(conn, settings, src, root, path, mtype, result)
        except Exception as e:  # one bad file must not stop the scan
            result.errors += 1
            if len(result.error_samples) < 20:
                result.error_samples.append(f"{path.name}: {e}")
        if progress:
            progress(result, path)
        if result.seen % 50 == 0:
            conn.commit()

    # Mark files that disappeared since the last scan (we never delete catalog rows).
    if not (cancel and cancel.is_set()):
        rows = conn.execute("SELECT id, path FROM media_files WHERE source_id=? AND missing=0", (source_id,)).fetchall()
        gone = [r["id"] for r in rows if r["path"] not in seen_paths]
        for mid in gone:
            conn.execute("UPDATE media_files SET missing=1 WHERE id=?", (mid,))
        result.missing = len(gone)

    status = "cancelled" if cancel and cancel.is_set() else "done"
    conn.execute(
        "UPDATE scan_runs SET finished_at=datetime('now'), files_seen=?, files_new=?, files_cloud_only=?, errors=?, status=? WHERE id=?",
        (result.seen, result.new, result.cloud_only, result.errors, status, run_id),
    )
    db.log(conn, "scan", f"source={source_id} seen={result.seen} new={result.new} cloud_only={result.cloud_only} errors={result.errors}")
    conn.commit()
    return result


def _index_file(conn, settings: Settings, src, root: Path, path: Path, mtype: str, result: ScanResult) -> None:
    st = os.stat(path)  # metadata only: safe for cloud placeholders
    avail = storage.availability(path, st)
    existing = conn.execute("SELECT * FROM media_files WHERE path=?", (str(path),)).fetchone()

    unchanged = (
        existing is not None
        and existing["size_bytes"] == st.st_size
        and abs(existing["mtime"] - st.st_mtime) < 1e-3
        and existing["availability"] == avail
        and (existing["fingerprint"] or not storage.is_readable_locally(avail))
    )
    if unchanged:
        conn.execute("UPDATE media_files SET last_seen=datetime('now'), missing=0 WHERE id=?", (existing["id"],))
        if avail == storage.CLOUD_ONLY:
            result.cloud_only += 1
        return

    row = {
        "source_id": src["id"], "path": str(path), "rel_path": str(path.relative_to(root)),
        "filename": path.name, "ext": path.suffix.lower(), "media_type": mtype,
        "size_bytes": st.st_size, "mtime": st.st_mtime, "availability": avail,
        "fingerprint": None, "probe_error": None, "thumb_path": None,
    }

    if avail == storage.CLOUD_ONLY:
        result.cloud_only += 1
    elif mtype in ("video", "audio"):
        row["fingerprint"] = fingerprint(path, st.st_size)
        try:
            row.update(probe(path))
        except Exception as e:
            row["probe_error"] = str(e)[:500]
        if mtype == "video" and not row["probe_error"]:
            thumb = settings.thumbs_dir / f"{row['fingerprint']}.jpg"
            try:
                if not thumb.exists():
                    make_thumbnail(path, thumb, row.get("duration_s"))
                row["thumb_path"] = str(thumb)
            except Exception as e:
                row["probe_error"] = f"thumbnail: {e}"[:500]
    else:  # images: fingerprint only for now
        row["fingerprint"] = fingerprint(path, st.st_size)

    cols = list(row.keys())
    placeholders = ",".join("?" for _ in cols)
    updates = ",".join(f"{c}=excluded.{c}" for c in cols if c != "path")
    conn.execute(
        f"INSERT INTO media_files({','.join(cols)}) VALUES ({placeholders}) "
        f"ON CONFLICT(path) DO UPDATE SET {updates}, last_seen=datetime('now'), missing=0",
        [row[c] for c in cols],
    )
    if existing is None:
        result.new += 1
    else:
        result.updated += 1


def duplicate_groups(conn: sqlite3.Connection, limit: int = 200) -> list[dict]:
    rows = conn.execute(
        """SELECT fingerprint, COUNT(*) n, SUM(size_bytes) total, GROUP_CONCAT(path, '|') paths
           FROM media_files WHERE fingerprint IS NOT NULL AND missing=0
           GROUP BY fingerprint HAVING n > 1 ORDER BY total DESC LIMIT ?""",
        (limit,),
    ).fetchall()
    return [{"fingerprint": r["fingerprint"], "count": r["n"], "bytes": r["total"], "paths": r["paths"].split("|")} for r in rows]
