"""Tells whether the test process still holds a file open."""

from __future__ import annotations

import os
import sys
from pathlib import Path


def is_open_here(path: Path) -> bool:
    """Whether this process holds *path* open; only Linux tells, and Windows refuses to delete such a file."""
    if sys.platform != "linux":
        return False
    return any(os.path.realpath(entry) == os.path.realpath(path) for entry in Path("/proc/self/fd").iterdir())


__all__ = ["is_open_here"]
