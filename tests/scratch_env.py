"""An environment that places the user's cache folder under a folder of the test, on every platform."""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pathlib import Path


def cache_environ(home: Path) -> dict[str, str]:
    """The variables each platform finds the cache folder by, all leading below *home*."""
    return {"HOME": str(home), "XDG_CACHE_HOME": str(home), "LOCALAPPDATA": str(home)}


def cache_folder(home: Path) -> Path:
    """Where :func:`cache_environ` puts sysdelta's cache folder on this platform."""
    base = home / "Library" / "Caches" if sys.platform == "darwin" else home
    return base / "sysdelta"


__all__ = ["cache_environ", "cache_folder"]
