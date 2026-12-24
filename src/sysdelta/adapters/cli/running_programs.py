"""The programs this process consists of, by the paths Windows notes them under."""

from __future__ import annotations

import os
import sys


def running_programs() -> tuple[str, ...]:
    """Return the full paths of the Python programs running sysdelta; none outside Windows, which alone notes them.

    A virtual environment's ``python.exe`` starts the base one, so both are named. Links are resolved, because
    uv's base path goes through a junction and Windows notes the folder behind it.

    Example:
        >>> running_programs() == () or sys.platform == "win32"
        True
    """
    if sys.platform != "win32":
        return ()
    found = (sys.executable, getattr(sys, "_base_executable", None))
    return tuple(sorted({os.path.realpath(path) for path in found if isinstance(path, str) and path}))


__all__ = ["running_programs"]
