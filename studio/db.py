"""SQLite catalog.

The catalog records what exists and where; it is the single source of truth
the AI layer reads from later. Physical files are never duplicated to
categorize them: relationships live here instead.
"""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

SCHEMA_VERSION = 1

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

-- A folder the user asked Content Studio to watch (Dropbox, iCloud, X10, SD card...).
CREATE TABLE IF NOT EXISTS sources (
    id          INTEGER PRIMARY KEY,
    path        TEXT NOT NULL UNIQUE,
    label       TEXT NOT NULL,
    kind        TEXT NOT NULL DEFAULT 'local',   -- local | dropbox | icloud | removable | archive
    allow_cloud_ai INTEGER NOT NULL DEFAULT 1,   -- 0 = never send anything from here to cloud AI
    added_at    TEXT NOT NULL DEFAULT (datetime('now'))
);

-- One row per physical file we have seen.
CREATE TABLE IF NOT EXISTS media_files (
    id            INTEGER PRIMARY KEY,
    source_id     INTEGER NOT NULL REFERENCES sources(id),
    path          TEXT NOT NULL UNIQUE,
    rel_path      TEXT NOT NULL,
    filename      TEXT NOT NULL,
    ext           TEXT NOT NULL,
    media_type    TEXT NOT NULL,                 -- video | image | audio
    size_bytes    INTEGER NOT NULL,
    mtime         REAL NOT NULL,
    availability  TEXT NOT NULL,                 -- local | cloud_only | pinned | unknown
    fingerprint   TEXT,                          -- fast partial-content hash; NULL until local
    sha256        TEXT,                          -- full hash, computed during verified copies
    duration_s    REAL,
    width         INTEGER,
    height        INTEGER,
    fps           REAL,
    video_codec   TEXT,
    audio_codec   TEXT,
    has_audio     INTEGER,
    rotation      INTEGER,
    orientation   TEXT,                          -- landscape | portrait | square
    recorded_at   TEXT,                          -- from container metadata when present
    camera        TEXT,                          -- make/model or inferred (iPhone, GoPro, DJI)
    thumb_path    TEXT,
    probe_error   TEXT,
    first_seen    TEXT NOT NULL DEFAULT (datetime('now')),
    last_seen     TEXT NOT NULL DEFAULT (datetime('now')),
    missing       INTEGER NOT NULL DEFAULT 0     -- 1 if it was not found on the last scan
);
CREATE INDEX IF NOT EXISTS ix_media_fingerprint ON media_files(fingerprint);
CREATE INDEX IF NOT EXISTS ix_media_recorded ON media_files(recorded_at);
CREATE INDEX IF NOT EXISTS ix_media_source ON media_files(source_id);

CREATE TABLE IF NOT EXISTS scan_runs (
    id          INTEGER PRIMARY KEY,
    source_id   INTEGER NOT NULL REFERENCES sources(id),
    started_at  TEXT NOT NULL DEFAULT (datetime('now')),
    finished_at TEXT,
    files_seen  INTEGER DEFAULT 0,
    files_new   INTEGER DEFAULT 0,
    files_cloud_only INTEGER DEFAULT 0,
    errors      INTEGER DEFAULT 0,
    status      TEXT NOT NULL DEFAULT 'running'
);

-- Every AI/analysis pass is logged so we never pay twice for unchanged media.
CREATE TABLE IF NOT EXISTS analyses (
    id          INTEGER PRIMARY KEY,
    media_id    INTEGER NOT NULL REFERENCES media_files(id),
    kind        TEXT NOT NULL,                   -- transcript | scenes | caption | embedding | ...
    model       TEXT NOT NULL,
    input_fingerprint TEXT NOT NULL,
    result_json TEXT NOT NULL,
    cost_usd    REAL DEFAULT 0,
    created_at  TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE(media_id, kind, model, input_fingerprint)
);

-- Tags, people, vehicles, trips, events... all as relationships, not folders.
CREATE TABLE IF NOT EXISTS entities (
    id    INTEGER PRIMARY KEY,
    kind  TEXT NOT NULL,                         -- person | vehicle | location | event | trip | project | tag
    name  TEXT NOT NULL,
    UNIQUE(kind, name)
);
CREATE TABLE IF NOT EXISTS media_entities (
    media_id  INTEGER NOT NULL REFERENCES media_files(id),
    entity_id INTEGER NOT NULL REFERENCES entities(id),
    source    TEXT NOT NULL DEFAULT 'user',      -- user | ai
    confidence REAL,
    PRIMARY KEY (media_id, entity_id)
);

-- Edit projects. The recipe JSON is the canonical, editor-independent edit.
CREATE TABLE IF NOT EXISTS edit_projects (
    id          INTEGER PRIMARY KEY,
    title       TEXT NOT NULL,
    stage       TEXT NOT NULL DEFAULT 'draft',   -- concept | approved | draft | revision | complete | archived
    recipe_json TEXT NOT NULL,
    created_at  TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at  TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS edit_versions (
    id          INTEGER PRIMARY KEY,
    project_id  INTEGER NOT NULL REFERENCES edit_projects(id),
    version     INTEGER NOT NULL,
    recipe_json TEXT NOT NULL,
    note        TEXT,
    outputs_json TEXT,                           -- rendered files and exported project paths
    created_at  TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE(project_id, version)
);

-- Append-only audit log of anything that touched the filesystem.
CREATE TABLE IF NOT EXISTS activity_log (
    id         INTEGER PRIMARY KEY,
    at         TEXT NOT NULL DEFAULT (datetime('now')),
    action     TEXT NOT NULL,
    detail     TEXT
);
"""


def connect(db_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db_path), check_same_thread=False, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.executescript(SCHEMA)
    conn.execute(
        "INSERT OR IGNORE INTO meta(key, value) VALUES ('schema_version', ?)", (str(SCHEMA_VERSION),)
    )
    conn.commit()
    return conn


@contextmanager
def transaction(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise


def log(conn: sqlite3.Connection, action: str, detail: str = "") -> None:
    conn.execute("INSERT INTO activity_log(action, detail) VALUES (?, ?)", (action, detail))
