"""Edit projects: save recipes with version history, render and export them."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from . import db
from .config import Settings
from .edit.export_otio import export_project
from .edit.recipe import EditRecipe
from .edit.render_ffmpeg import render


def create(conn: sqlite3.Connection, recipe: EditRecipe, note: str = "initial") -> int:
    with db.transaction(conn):
        pid = conn.execute(
            "INSERT INTO edit_projects(title, recipe_json) VALUES (?, ?)", (recipe.title, recipe.model_dump_json())
        ).lastrowid
        conn.execute(
            "INSERT INTO edit_versions(project_id, version, recipe_json, note) VALUES (?, 1, ?, ?)",
            (pid, recipe.model_dump_json(), note),
        )
    return pid


def revise(conn: sqlite3.Connection, project_id: int, recipe: EditRecipe, note: str) -> int:
    """Save a new version. Earlier versions are kept, so any revision can be undone."""
    with db.transaction(conn):
        v = conn.execute("SELECT COALESCE(MAX(version), 0) + 1 FROM edit_versions WHERE project_id=?",
                         (project_id,)).fetchone()[0]
        conn.execute("INSERT INTO edit_versions(project_id, version, recipe_json, note) VALUES (?, ?, ?, ?)",
                     (project_id, v, recipe.model_dump_json(), note))
        conn.execute("UPDATE edit_projects SET recipe_json=?, title=?, stage='revision', updated_at=datetime('now') WHERE id=?",
                     (recipe.model_dump_json(), recipe.title, project_id))
    return v


def load(conn: sqlite3.Connection, project_id: int, version: int | None = None) -> EditRecipe:
    if version is None:
        row = conn.execute("SELECT recipe_json FROM edit_projects WHERE id=?", (project_id,)).fetchone()
    else:
        row = conn.execute("SELECT recipe_json FROM edit_versions WHERE project_id=? AND version=?",
                           (project_id, version)).fetchone()
    if not row:
        raise KeyError(f"project {project_id} version {version} not found")
    return EditRecipe.model_validate_json(row["recipe_json"])


def build(conn: sqlite3.Connection, settings: Settings, project_id: int, encoder: str = "auto") -> dict:
    """Render every output format and export the Resolve project for the latest version."""
    recipe = load(conn, project_id)
    v = conn.execute("SELECT MAX(version) FROM edit_versions WHERE project_id=?", (project_id,)).fetchone()[0]
    out = settings.projects_dir / f"{project_id:04d}" / f"v{v:03d}"
    renders = render(recipe, out, encoder=encoder)
    files = export_project(recipe, out)
    outputs = {
        "folder": str(out),
        "renders": [{"file": str(r.output), "format": r.spec.name, "encoder": r.encoder,
                     "seconds": round(r.seconds, 1)} for r in renders],
        "project_files": {k: str(p) for k, p in files.items()},
        "duration_s": round(recipe.duration, 2),
    }
    with db.transaction(conn):
        conn.execute("UPDATE edit_versions SET outputs_json=? WHERE project_id=? AND version=?",
                     (json.dumps(outputs), project_id, v))
        conn.execute("UPDATE edit_projects SET stage='draft', updated_at=datetime('now') WHERE id=?", (project_id,))
        db.log(conn, "project.build", f"project={project_id} v={v} -> {out}")
    return outputs


def list_projects(conn: sqlite3.Connection) -> list[dict]:
    rows = conn.execute(
        """SELECT p.id, p.title, p.stage, p.updated_at, v.version, v.outputs_json
           FROM edit_projects p JOIN edit_versions v ON v.project_id = p.id
           AND v.version = (SELECT MAX(version) FROM edit_versions WHERE project_id = p.id)
           ORDER BY p.updated_at DESC"""
    ).fetchall()
    return [{**{k: r[k] for k in ("id", "title", "stage", "updated_at", "version")},
             "outputs": json.loads(r["outputs_json"]) if r["outputs_json"] else None} for r in rows]


def is_inside(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except ValueError:
        return False
