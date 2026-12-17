from pathlib import Path

import pytest

from studio import db, scanner
from studio.analysis import action, cache, talk
from studio.config import get_settings
from studio.demo import make_samples


def W(words, t0=0.0, step=0.3):
    out, t = [], t0
    for w in words.split():
        out.append({"start": round(t, 3), "end": round(t + step - 0.05, 3), "word": w, "p": 0.9})
        t += step
    return out


def test_talk_keeps_last_take_and_drops_fillers():
    words = (
        W("so today we are going to", 0.0)            # false start
        + W("so today we are going to the SEMA show", 3.0)
        + W("um", 6.0)
        + W("this car is insane", 7.5)
    )
    cl = talk.cut_list({"duration": 10, "words": words})
    texts = [s["text"] for s in cl["segments"]]
    assert texts[0].startswith("so today we are going to the SEMA show")
    assert any("insane" in t for t in texts)
    assert not any(t.strip() == "um" for t in texts)
    reasons = {r["reason"].split()[0] for r in cl["removed"]}
    assert {"earlier", "filler"} <= reasons
    for a, b in zip(cl["segments"], cl["segments"][1:]):
        assert a["end"] <= b["start"]


@pytest.fixture(scope="module")
def samples(tmp_path_factory):
    return make_samples(tmp_path_factory.mktemp("s"), seconds=5.0)


def test_action_measure_and_rank(samples):
    m1 = action.measure(samples["clip_a_landscape"], has_audio=True)
    m2 = action.measure(samples["clip_b_landscape"], has_audio=False)
    assert len(m1["motion"]) >= 5 and max(m1["loudness"]) > -70
    ranked = action.rank_moments({1: m1, 2: m2}, window=2, top=4)
    assert ranked and ranked[0]["media_id"] == 1  # moving + loud beats static bars
    assert all(0 <= r["start"] < r["end"] for r in ranked)


def test_contact_strip(tmp_path, samples):
    p = action.contact_strip(samples["clip_c_portrait"], 0.5, 3.0, tmp_path / "s.jpg")
    assert p.exists() and p.stat().st_size > 1000


def test_cache_by_fingerprint(tmp_path, samples):
    s = get_settings(tmp_path / "h")
    conn = db.connect(s.db_path)
    scanner.scan_source(conn, s, scanner.add_source(conn, samples["music"].parent))
    mid = conn.execute("SELECT id FROM media_files WHERE filename='clip_a_landscape.mp4'").fetchone()["id"]
    calls = []
    for _ in range(2):
        cache.cached(conn, mid, "action", "m1", lambda: calls.append(1) or {"x": 1})
    assert calls == [1]


def test_mcp_tools_registered():
    import asyncio
    from studio import mcp_server
    names = {t.name for t in asyncio.run(mcp_server.mcp.list_tools())}
    assert {"transcribe_clip", "talk_cut_list", "find_action_moments", "view_moment", "get_shoot",
            "render_edit", "save_edit", "recipe_from_cut_list"} <= names


def test_vocab_fix_is_conservative():
    from studio.analysis.transcribe import fix_vocabulary
    words = W("enjoy the i8 at sima this year") + W("shout out Beamer Network", 3)
    words += W("if you want to attempt one", 6)
    segs = [{"start": 0, "end": 10, "text": " ".join(w["word"] for w in words)}]
    fix_vocabulary(words, segs, ["SEMA", "Bimmer Network", "a tenth", "i8"])
    text = " ".join(w["word"] for w in words)
    assert "SEMA" in text and "Bimmer Network" in text
    assert "attempt one" in text
    assert "SEMA" in segs[0]["text"]


def test_shoot_grid(tmp_path, samples):
    from studio.analysis.action import shoot_grid
    items = [(f"#{i} {p.name}", p, 1.0) for i, p in enumerate(v for k, v in samples.items() if k != "music")]
    g = shoot_grid(items, tmp_path / "g.jpg", cols=3)
    assert g.exists() and g.stat().st_size > 2000
