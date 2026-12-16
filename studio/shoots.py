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


def get_shoot(folder: Path) -> dict:
    """Ask the sync app to keep this folder on the PC (downloads it in the background)."""
    folder = Path(folder)
    _attrib(folder, ["+P", "-U"])
    return summary(folder)


def free_shoot(folder: Path) -> dict:
    """Ask the sync app to make this folder online-only again (frees disk space, keeps the cloud copy)."""
    folder = Path(folder)
    _attrib(folder, ["-P", "+U"])
    return summary(folder)
