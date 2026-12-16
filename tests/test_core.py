import json
import os
from pathlib import Path

import pytest

from studio import db, scanner, storage
from studio.config import get_settings
from studio.demo import demo_recipe, make_samples
from studio.edit.export_otio import build_timeline, captions_srt
from studio.edit.recipe import EditRecipe, Transition, VideoClip


@pytest.fixture(scope="session")
def samples(tmp_path_factory):
    return make_samples(tmp_path_factory.mktemp("samples"), seconds=4.0)


def test_cloud_attribute_classification():
    assert storage.classify_attributes(0x20) == storage.LOCAL
    assert storage.classify_attributes(0x00400000 | 0x20) == storage.CLOUD_ONLY  # Dropbox online-only
    assert storage.classify_attributes(0x00001000) == storage.CLOUD_ONLY
    assert storage.classify_attributes(0x00080000) == storage.PINNED


def test_scan_is_read_only_and_catalogs(tmp_path, samples):
    src = samples["clip_a_landscape"].parent
    before = {p: (p.stat().st_size, p.stat().st_mtime) for p in src.iterdir()}
    settings = get_settings(tmp_path / "home")
    conn = db.connect(settings.db_path)
    sid = scanner.add_source(conn, src)
    r = scanner.scan_source(conn, settings, sid)
    assert r.seen == 5 and r.new == 5 and r.errors == 0
    after = {p: (p.stat().st_size, p.stat().st_mtime) for p in src.iterdir()}
    assert before == after, "scanner must not modify source folders"
    row = conn.execute("SELECT * FROM media_files WHERE filename='clip_c_portrait.mp4'").fetchone()
    assert row["orientation"] == "portrait" and row["width"] == 1080 and row["thumb_path"]
    # rescan is incremental
    r2 = scanner.scan_source(conn, settings, sid)
    assert r2.new == 0 and r2.updated == 0


def test_cloud_only_files_are_never_read(tmp_path, monkeypatch, samples):
    src = samples["clip_a_landscape"].parent
    monkeypatch.setattr(storage, "availability", lambda p, st=None: storage.CLOUD_ONLY)
    import studio.scanner as sc
    monkeypatch.setattr(sc, "fingerprint", lambda *a: pytest.fail("read a cloud-only file"))
    monkeypatch.setattr(sc, "probe", lambda *a: pytest.fail("probed a cloud-only file"))
    settings = get_settings(tmp_path / "home")
    conn = db.connect(settings.db_path)
    r = scanner.scan_source(conn, settings, scanner.add_source(conn, src))
    assert r.cloud_only == r.seen == 5


def test_recipe_timeline_math(samples):
    rec = demo_recipe(samples)
    # 3 + 2 + 4/2 + 3 - 0.5 - 0.6
    assert rec.duration == pytest.approx(8.9)
    with pytest.raises(ValueError):
        VideoClip(source="x.mp4", in_s=3, out_s=2)
    with pytest.raises(ValueError):
        EditRecipe(title="t", clips=[
            VideoClip(source="a", in_s=0, out_s=1),
            VideoClip(source="b", in_s=0, out_s=1, transition_in=Transition(kind="dissolve", duration=1.5)),
        ])


def test_otio_export(samples):
    rec = demo_recipe(samples)
    tl = build_timeline(rec, rec.outputs[1])
    names = [t.name for t in tl.tracks]
    assert names[:2] == ["V1", "A1"] and names[2].startswith("A2")
    assert len(tl.tracks[0].markers) == 3
    assert "00:00:02,200 --> 00:00:04,600" in captions_srt(rec.text)


def test_render_both_formats(tmp_path, samples):
    from studio.edit.render_ffmpeg import render
    from studio.probe import probe
    rec = demo_recipe(samples)
    res = render(rec, tmp_path, encoder="libx264")
    assert {r.spec.name for r in res} == {"vertical", "horizontal"}
    for r in res:
        meta = probe(r.output)
        assert (meta["width"], meta["height"]) == (r.spec.width, r.spec.height)
        assert meta["duration_s"] == pytest.approx(rec.duration, abs=0.15)
        assert meta["has_audio"] == 1


def test_api_smoke(tmp_path, samples):
    from fastapi.testclient import TestClient
    from studio.api import create_app
    app = create_app(get_settings(tmp_path / "home"))
    c = TestClient(app)
    assert c.get("/api/status").json()["library"]["total"] == 0
    sid = c.post("/api/sources", json={"path": str(samples["music"].parent)}).json()["id"]
    assert c.post("/api/sources", json={"path": str(tmp_path / "nope")}).status_code == 400
    assert c.get("/ui/index.html").status_code == 200
    assert c.get("/api/output", params={"path": str(samples["music"])}).status_code == 404  # outside data dir
    assert sid
