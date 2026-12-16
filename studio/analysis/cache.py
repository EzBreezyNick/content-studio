"""Analysis cache: every result is stored by (clip fingerprint, kind, model).

The same clip is never analyzed twice with the same model, even if it moves
folders, because the key is the content fingerprint, not the path.
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any, Callable

from .. import db


def get(conn: sqlite3.Connection, media_id: int, kind: str, model: str) -> Any | None:
    row = conn.execute("SELECT fingerprint FROM media_files WHERE id=?", (media_id,)).fetchone()
    if not row or not row["fingerprint"]:
        return None
    hit = conn.execute(
        """SELECT a.result_json FROM analyses a JOIN media_files m ON m.id = a.media_id
           WHERE m.fingerprint=? AND a.kind=? AND a.model=? AND a.input_fingerprint=?
           ORDER BY a.id DESC LIMIT 1""",
        (row["fingerprint"], kind, model, row["fingerprint"]),
    ).fetchone()
    return json.loads(hit["result_json"]) if hit else None


def put(conn: sqlite3.Connection, media_id: int, kind: str, model: str, result: Any, cost_usd: float = 0.0) -> None:
    fp = conn.execute("SELECT fingerprint FROM media_files WHERE id=?", (media_id,)).fetchone()["fingerprint"]
    with db.transaction(conn):
        conn.execute(
            """INSERT INTO analyses(media_id, kind, model, input_fingerprint, result_json, cost_usd)
               VALUES (?, ?, ?, ?, ?, ?)
               ON CONFLICT(media_id, kind, model, input_fingerprint) DO UPDATE SET result_json=excluded.result_json""",
            (media_id, kind, model, fp, json.dumps(result), cost_usd),
        )


def cached(conn: sqlite3.Connection, media_id: int, kind: str, model: str, compute: Callable[[], Any]) -> Any:
    hit = get(conn, media_id, kind, model)
    if hit is not None:
        return hit
    result = compute()
    put(conn, media_id, kind, model, result)
    return result
