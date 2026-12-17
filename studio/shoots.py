"""Get a Dropbox/iCloud shoot onto this PC, and free the space again afterwards.

Both use the Windows Cloud Files "pinned"/"unpinned" attributes, the same thing
Explorer's "Make available offline" / "Free up space" (Dropbox: "Make available
offline" / "Make online-only") menu items set. Nothing is moved, renamed or
deleted: the sync app downloads or evicts the local copy itself.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from . import storage
from .probe import media_type_for


def summary(folder: Path) -> dict:
    """How much of a folder's media is on this PC vs cloud-only (metadata only, no downloads)."""
    total = local = cloud = n = n_cloud = 0
    for p in folder.rglob("*"):
        if not p.is_file() or not media_type_for(p):
            continue
        st = p.stat()
        n += 1
        total += st.st_size
        if storage.availability(p, st) == storage.CLOUD_ONLY:
            cloud += st.st_size
            n_cloud += 1
        else:
            local += st.st_size
    return {"folder": str(folder), "files": n, "cloud_only_files": n_cloud, "bytes_total": total,
            "bytes_local": local, "bytes_to_download": cloud}


def _attrib(folder: Path, flags: list[str]) -> None:
    if sys.platform != "win32":
        raise RuntimeError("Only supported on Windows")
    res = subprocess.run(["attrib", *flags, str(folder / "*"), "/S", "/D"], capture_output=True, text=True,
                         creationflags=0x08000000)
    if res.returncode != 0:
        raise RuntimeError(res.stderr or res.stdout)


def get_shoot(folder: Path, progress=None) -> dict:
    """Bring a shoot onto this PC.

    First pins the folder ("always keep on this device"). Dropbox does not always act on that, so any
    file still online-only is then read through once, which makes the sync app download it. Reading
    never changes the file.
    """
    folder = Path(folder)
    try:
        _attrib(folder, ["+P", "-U"])
    except RuntimeError:
        pass
    for p in sorted(folder.rglob("*")):
        if p.is_file() and media_type_for(p) and storage.availability(p) == storage.CLOUD_ONLY:
            with open(p, "rb") as f:
                while f.read(8 << 20):
                    pass
            if progress:
                progress(p)
    return summary(folder)


def free_shoot(folder: Path) -> dict:
    """Ask the sync app to make this folder online-only again (frees disk space, keeps the cloud copy).

    If Dropbox ignores this, use Dropbox's own right-click "Make online-only" on the folder."""
    folder = Path(folder)
    _attrib(folder, ["-P", "+U"])
    return summary(folder)
