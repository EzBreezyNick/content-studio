"""Where Content Studio keeps its own data.

Content Studio never writes into your footage folders. Everything it creates
(the catalog database, thumbnails, renders, project files) lives under one
data directory, which defaults to Documents\\ContentStudio Data on Windows and
can be moved (for example onto the X10 SSD) with the CONTENT_STUDIO_HOME
environment variable.
"""

from __future__ import annotations

import os
import shutil
import sys
from dataclasses import dataclass
from pathlib import Path


def _default_home() -> Path:
    env = os.environ.get("CONTENT_STUDIO_HOME")
    if env:
        return Path(env).expanduser()
    if sys.platform == "win32":
        # Not AppData: apps installed as Windows packages (including the Claude app) get a private,
        # redirected AppData, so the same path would point at different files depending on who
        # launched Content Studio. A normal folder is the same for everyone.
        return Path.home() / "Documents" / "ContentStudio Data"
    return Path.home() / ".content-studio"


@dataclass(frozen=True)
class Settings:
    home: Path

    @property
    def db_path(self) -> Path:
        return self.home / "catalog.sqlite3"

    @property
    def thumbs_dir(self) -> Path:
        return self.home / "cache" / "thumbs"

    @property
    def renders_dir(self) -> Path:
        return self.home / "renders"

    @property
    def projects_dir(self) -> Path:
        return self.home / "projects"

    def ensure_dirs(self) -> None:
        for d in (self.home, self.thumbs_dir, self.renders_dir, self.projects_dir):
            d.mkdir(parents=True, exist_ok=True)


def get_settings(home: Path | None = None) -> Settings:
    s = Settings(home=Path(home) if home else _default_home())
    s.ensure_dirs()
    return s


def find_tool(name: str) -> str | None:
    """Locate ffmpeg/ffprobe on PATH, or in common Windows install locations."""
    found = shutil.which(name)
    if found:
        return found
    if sys.platform == "win32":
        exe = name + ".exe"
        candidates = [
            Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "WinGet" / "Links" / exe,
            Path("C:/ffmpeg/bin") / exe,
            Path(os.environ.get("ProgramFiles", "C:/Program Files")) / "ffmpeg" / "bin" / exe,
        ]
        winget_pkgs = Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "WinGet" / "Packages"
        if winget_pkgs.is_dir():
            candidates += sorted(winget_pkgs.glob(f"Gyan.FFmpeg*/**/bin/{exe}"))
        for c in candidates:
            if c.is_file():
                return str(c)
    return None


def require_tool(name: str) -> str:
    path = find_tool(name)
    if not path:
        raise RuntimeError(
            f"{name} was not found. Install FFmpeg (winget install Gyan.FFmpeg) and restart the terminal."
        )
    return path


def default_font() -> str | None:
    """A TrueType font for captions and text layers."""
    candidates = [
        "C:/Windows/Fonts/segoeuib.ttf",
        "C:/Windows/Fonts/arialbd.ttf",
        "C:/Windows/Fonts/arial.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
    ]
    for c in candidates:
        if Path(c).is_file():
            return c
    return None
