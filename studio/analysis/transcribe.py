"""Speech transcription with word timestamps (faster-whisper, local).

Runs on the NVIDIA GPU when CUDA libraries are available (float16), else CPU
(int8). We use faster-whisper rather than WhisperX: same Whisper models and
word timestamps, but no PyTorch, so the Windows GPU install is a plain pip
install (nvidia-cublas-cu12 + nvidia-cudnn-cu12) instead of swapping torch builds.
"""

from __future__ import annotations

import os
import sys
import tempfile
from functools import lru_cache
from pathlib import Path

from ..config import require_tool
from ..probe import run

# Words Whisper should spell right. Extend in <data dir>/vocabulary.txt (one term per line).
DEFAULT_VOCAB = [
    "SEMA", "Driven Studios", "Bimmer Network", "Dynamic Auto Works", "Young Breezy World", "Sick Air", "BMW", "i8", "M3", "M4", "B58", "S58",
    "Porsche", "GT3", "Mercedes-AMG", "Audi", "Toyota Supra", "Honda", "Subaru", "LS swap", "turbo",
    "wheel horsepower", "dyno", "widebody", "coilovers", "booth", "GoPro", "DJI", "snowboarding",
]
GPU_MODEL = "large-v3"
CPU_MODEL = "small"


def _add_nvidia_dll_dirs() -> None:
    """pip's nvidia-* wheels put their DLLs in site-packages/nvidia/*/bin; Windows needs them registered."""
    if sys.platform != "win32":
        return
    try:
        import nvidia  # type: ignore
    except ImportError:
        return
    for base in getattr(nvidia, "__path__", []):
        for bin_dir in Path(base).glob("*/bin"):
            try:
                os.add_dll_directory(str(bin_dir))
            except OSError:
                pass
            os.environ["PATH"] = str(bin_dir) + os.pathsep + os.environ.get("PATH", "")


@lru_cache(maxsize=1)
def device() -> tuple[str, str, str]:
    """(device, compute_type, model_name) for this machine."""
    _add_nvidia_dll_dirs()
    try:
        import ctranslate2

        if ctranslate2.get_cuda_device_count() > 0:
            return "cuda", "float16", os.environ.get("CS_WHISPER_MODEL", GPU_MODEL)
    except Exception:
        pass
    return "cpu", "int8", os.environ.get("CS_WHISPER_MODEL", CPU_MODEL)


@lru_cache(maxsize=2)
def _model(name: str, dev: str, compute: str):
    from faster_whisper import WhisperModel

    return WhisperModel(name, device=dev, compute_type=compute)


def model_id() -> str:
    """Cache key: model + precision + vocabulary (editing vocabulary.txt re-transcribes on next request)."""
    import hashlib

    dev, compute, name = device()
    vh = hashlib.sha1("|".join(vocabulary()).encode()).hexdigest()[:8]
    return f"faster-whisper:{name}:{compute}:fix-{vh}"


def extract_audio(src: Path, dest: Path) -> Path:
    res = run([require_tool("ffmpeg"), "-v", "error", "-y", "-i", str(src), "-vn", "-ac", "1", "-ar", "16000",
               "-c:a", "pcm_s16le", str(dest)], timeout=3600)
    if res.returncode != 0:
        raise RuntimeError(res.stderr.strip() or "audio extraction failed")
    return dest


def vocabulary() -> list[str]:
    from ..config import get_settings

    words = list(DEFAULT_VOCAB)
    f = get_settings().home / "vocabulary.txt"
    if f.is_file():
        words += [w.strip() for w in f.read_text(encoding="utf-8").splitlines() if w.strip() and not w.startswith("#")]
    return list(dict.fromkeys(words))


def transcribe(path: Path, language: str | None = None) -> dict:
    """Return {"language", "duration", "segments": [...], "words": [{start,end,word,p}]}."""
    dev, compute, name = device()
    try:
        model = _model(name, dev, compute)
    except Exception:
        if dev == "cpu":
            raise
        dev, compute, name = "cpu", "int8", CPU_MODEL  # CUDA problem: keep going on CPU
        model = _model(name, dev, compute)

    with tempfile.TemporaryDirectory(prefix="cs_asr_") as td:
        wav = extract_audio(path, Path(td) / "audio.wav")
        segments, info = model.transcribe(
            str(wav), language=language, word_timestamps=True, vad_filter=True,
            vad_parameters={"min_silence_duration_ms": 300}, condition_on_previous_text=False,
        )
        segs, words = [], []
        for s in segments:
            segs.append({"start": round(s.start, 3), "end": round(s.end, 3), "text": s.text.strip()})
            for w in s.words or []:
                words.append({"start": round(w.start, 3), "end": round(w.end, 3), "word": w.word.strip(),
                              "p": round(w.probability, 3)})
    fix_vocabulary(words, segs, vocabulary())
    return {"language": info.language, "duration": round(info.duration, 3), "model": f"{name}:{compute}:{dev}",
            "segments": segs, "words": words}


def _n(s: str) -> str:
    return "".join(ch for ch in s.lower() if ch.isalnum())


def fix_vocabulary(words: list[dict], segments: list[dict], vocab: list[str], threshold: float = 0.75) -> int:
    """Correct misheard spellings of known names after transcription.

    Biasing Whisper with a vocabulary prompt made it invent phrases ("attempt one" -> "a tenth"), so we
    transcribe neutrally and only replace word runs that already sound almost the same as a known term
    ("sima" -> "SEMA", "Beamer Network" -> "Bimmer Network"). Terms under 4 letters are never forced.
    """
    from difflib import SequenceMatcher

    fixes = 0
    for term in sorted(vocab, key=lambda t: -len(t.split())):
        parts = term.split()
        k, target = len(parts), _n(term)
        if len(target) < 4:
            continue
        for i in range(len(words) - k + 1):
            run_ = words[i:i + k]
            heard = _n("".join(w["word"] for w in run_))
            if not heard or heard == target:
                continue
            if heard[0] != target[0] and not (heard[0] in "bp" and target[0] in "bp"):
                continue
            if SequenceMatcher(None, heard, target).ratio() >= threshold:
                old = " ".join(w["word"] for w in run_)
                trail = "".join(ch for ch in run_[-1]["word"] if not ch.isalnum())[-1:] if run_[-1]["word"][-1:] in ".,!?" else ""
                run_[0]["word"] = term + (trail if k == 1 else "")
                for w in run_[1:]:
                    w["word"] = ""
                if k > 1 and trail:
                    run_[0]["word"] += trail
                run_[0]["end"] = run_[-1]["end"]
                for seg in segments:
                    if seg["start"] <= run_[0]["start"] < seg["end"] + 0.01:
                        seg["text"] = seg["text"].replace(old.strip(" .,!?"), term, 1)
                fixes += 1
    words[:] = [w for w in words if w["word"]]
    return fixes


def as_text(t: dict, max_chars: int = 20000) -> str:
    """Timestamped transcript for Claude to read."""
    lines = [f"[{s['start']:7.2f}-{s['end']:7.2f}] {s['text']}" for s in t["segments"]]
    out = "\n".join(lines)
    return out if len(out) <= max_chars else out[:max_chars] + "\n...(truncated)"
