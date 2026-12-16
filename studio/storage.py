"""Cloud-placeholder awareness.

Dropbox and iCloud on Windows both use the Windows Cloud Files API. A file that
is "online-only" still shows up with its full size in Explorer, but its bytes
are not on disk: reading it (hashing it, running ffprobe on it) silently
triggers a download. We must never do that by accident.

os.stat() only reads metadata, which does not trigger a download, so we use the
file attributes it returns to classify each file before touching its contents.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

# Windows file attribute flags (winnt.h)
FILE_ATTRIBUTE_OFFLINE = 0x00001000
FILE_ATTRIBUTE_RECALL_ON_OPEN = 0x00040000
FILE_ATTRIBUTE_PINNED = 0x00080000  # "Always keep on this device"
FILE_ATTRIBUTE_UNPINNED = 0x00100000  # "Free up space" requested
FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS = 0x00400000

CLOUD_ONLY_MASK = FILE_ATTRIBUTE_OFFLINE | FILE_ATTRIBUTE_RECALL_ON_OPEN | FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS

LOCAL = "local"
CLOUD_ONLY = "cloud_only"
PINNED = "pinned"
UNKNOWN = "unknown"


def classify_attributes(attrs: int) -> str:
    if attrs & CLOUD_ONLY_MASK:
        return CLOUD_ONLY
    if attrs & FILE_ATTRIBUTE_PINNED:
        return PINNED
    return LOCAL


def availability(path: Path, st: os.stat_result | None = None) -> str:
    """Return local | cloud_only | pinned without reading file contents."""
    try:
        st = st or os.stat(path)
    except OSError:
        return UNKNOWN
    attrs = getattr(st, "st_file_attributes", None)
    if attrs is None:
        # Not Windows. Treat sparse/zero-block files as not local (macOS/Linux cloud mounts).
        blocks = getattr(st, "st_blocks", None)
        if blocks is not None and st.st_size > 0 and blocks == 0:
            return CLOUD_ONLY
        return LOCAL
    return classify_attributes(attrs)


def is_readable_locally(avail: str) -> bool:
    return avail in (LOCAL, PINNED)


def guess_source_kind(path: Path) -> str:
    p = str(path).lower().replace("\\", "/")
    if "/dropbox" in p:
        return "dropbox"
    if "icloud" in p:
        return "icloud"
    if sys.platform == "win32":
        drive = os.path.splitdrive(str(path))[0]
        if drive and drive.upper() != os.environ.get("SystemDrive", "C:").upper():
            return "removable"
    return "local"


def disk_usage(path: Path) -> dict:
    import shutil

    u = shutil.disk_usage(path)
    return {"total": u.total, "used": u.used, "free": u.free}


__all__ = [
    "availability",
    "classify_attributes",
    "is_readable_locally",
    "guess_source_kind",
    "disk_usage",
    "LOCAL",
    "CLOUD_ONLY",
    "PINNED",
    "UNKNOWN",
]
