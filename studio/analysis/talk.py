"""Talk mode: turn a word-timestamped transcript into a cut list.

This is the deterministic first pass. It removes filler words, dead air,
false starts and earlier takes of a repeated line (keeping the last take).
Claude then reviews the proposed cut list against the transcript, adjusts it
for story (setups, reactions, pauses that land), and you approve it.
"""

from __future__ import annotations

import re
from difflib import SequenceMatcher

FILLERS = {"um", "umm", "uh", "uhh", "uhm", "erm", "er", "ah", "hmm", "mm", "mhm"}
PAD_BEFORE = 0.08
PAD_AFTER = 0.12


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9' ]+", "", text.lower()).strip()


def _utterances(words: list[dict], gap: float) -> list[list[dict]]:
    out: list[list[dict]] = []
    for w in words:
        if out and w["start"] - out[-1][-1]["end"] <= gap:
            out[-1].append(w)
        else:
            out.append([w])
    return out


def _text(u: list[dict]) -> str:
    return " ".join(w["word"] for w in u).strip()


def _is_retake(a: str, b: str) -> bool:
    """True if utterance a looks like an earlier/abandoned take of b."""
    a, b = _norm(a), _norm(b)
    if not a or not b:
        return False
    aw, bw = a.split(), b.split()
    if len(aw) <= len(bw) and bw[: len(aw)] == aw:  # false start: a is a prefix of b
        return True
    n = min(len(aw), len(bw), 6)
    if n >= 3 and SequenceMatcher(None, aw[:n], bw[:n]).ratio() >= 0.8:  # same opening = another take
        return True
    return SequenceMatcher(None, a, b).ratio() >= 0.85


def cut_list(transcript: dict, utterance_gap: float = 0.6, merge_gap: float = 0.35,
             lookahead: int = 3) -> dict:
    words = [w for w in transcript.get("words", []) if w.get("word")]
    removed: list[dict] = []
    utts = _utterances(words, utterance_gap)

    keep_utt = [True] * len(utts)
    for i, u in enumerate(utts):
        for j in range(i + 1, min(len(utts), i + 1 + lookahead)):
            if _is_retake(_text(u), _text(utts[j])):
                keep_utt[i] = False
                removed.append({"start": u[0]["start"], "end": u[-1]["end"], "text": _text(u),
                                "reason": f"earlier take of line at {utts[j][0]['start']:.2f}s"})
                break

    kept_words: list[dict] = []
    for u, k in zip(utts, keep_utt):
        if not k:
            continue
        for w in u:
            if _norm(w["word"]) in FILLERS:
                removed.append({"start": w["start"], "end": w["end"], "text": w["word"], "reason": "filler"})
            else:
                kept_words.append(w)

    # Merge kept words into continuous pieces.
    pieces: list[list[dict]] = []
    for w in kept_words:
        if pieces and w["start"] - pieces[-1][-1]["end"] <= merge_gap:
            pieces[-1].append(w)
        else:
            pieces.append([w])

    # Pad each piece without reaching into removed words or overlapping neighbours.
    all_words = sorted(words, key=lambda w: w["start"])
    segs = []
    for p in pieces:
        s, e = p[0]["start"], p[-1]["end"]
        prev_end = max((w["end"] for w in all_words if w["end"] <= s and w is not p[0]), default=0.0)
        next_start = min((w["start"] for w in all_words if w["start"] >= e and w is not p[-1]), default=e + 1.0)
        segs.append({"start": max(prev_end, s - PAD_BEFORE, 0.0), "end": min(next_start, e + PAD_AFTER),
                     "text": _text(p)})
    for a, b in zip(segs, segs[1:]):
        if a["end"] > b["start"]:
            mid = (a["end"] + b["start"]) / 2
            a["end"] = b["start"] = mid
    for s in segs:
        s["start"], s["end"] = round(s["start"], 3), round(s["end"], 3)

    raw = transcript.get("duration") or (words[-1]["end"] if words else 0)
    kept = sum(s["end"] - s["start"] for s in segs)
    return {"segments": segs, "removed": sorted(removed, key=lambda r: r["start"]),
            "raw_duration": round(raw, 2), "cut_duration": round(kept, 2)}
