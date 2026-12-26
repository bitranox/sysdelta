"""Run the real CLI in a subprocess with none of the developer's configuration or ``LOG_*`` variables.

The child gets this interpreter running ``python -m sysdelta``, the working directory as every home
directory, and the parent's environment without the app-prefixed, ``LOG_*`` and
``LIB_LAYERED_CONFIG*`` variables, except the system-layer redirect the rootdir conftest set (so the
child still reads the test's app and host layers, never the machine's). Imported by bare name, like
``layer_roots``: ``pythonpath`` in pyproject puts ``tests/`` on ``sys.path``.
"""

from __future__ import annotations

import os
import subprocess
import sys
from typing import TYPE_CHECKING

from layer_roots import SYSTEM_LAYER_ROOT_VARIABLES

from sysdelta import __init__conf__

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

__all__ = ["APP_PREFIX", "run_isolated_cli", "start_isolated"]

#: The prefix of the app's own environment variables (``SYSDELTA___LIB_LOG_RICH__CONSOLE_LEVEL``).
APP_PREFIX = __init__conf__.LAYEREDCONF_SLUG.upper().replace("-", "_")
_HOMES = ("HOME", "USERPROFILE", "XDG_CONFIG_HOME", "APPDATA", "LOCALAPPDATA")


def _inherited(name: str) -> bool:
    """Keep the system-layer redirect the autouse fixture set; drop the developer's own config variables."""
    return name in SYSTEM_LAYER_ROOT_VARIABLES or not name.startswith((APP_PREFIX, "LOG_", "LIB_LAYERED_CONFIG"))


def _clean_environ(home: Path, env: Mapping[str, str] | None = None) -> dict[str, str]:
    """The parent's environment without the developer's configuration, *home* as every home directory, plus *env*."""
    clean = {k: v for k, v in os.environ.items() if _inherited(k)}
    clean.update(dict.fromkeys(_HOMES, str(home)))
    clean.update(env or {})
    return clean


def start_isolated(home: Path, program: Path, *args: str, env: Mapping[str, str]) -> subprocess.Popen[str]:
    """Start the Python file *program* in the cleaned environment plus ``env`` and do not wait for it.

    It is a process group of its own on Windows, because Ctrl-Break goes to a whole group.
    """
    return subprocess.Popen(  # noqa: S603 - fixed argv: this interpreter running a program of the tests
        [sys.executable, str(program), *args],
        env=_clean_environ(home, env),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        encoding="utf-8",
        errors="replace",
        creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if sys.platform == "win32" else 0,
    )


def run_isolated_cli(cwd: Path, *args: str, env: Mapping[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    """Run ``python -m sysdelta *args`` in ``cwd``; ``env`` is added on top of the cleaned environment."""
    return subprocess.run(  # noqa: S603 - fixed argv: this interpreter running this package
        [sys.executable, "-m", "sysdelta", *args],
        cwd=cwd,
        env=_clean_environ(cwd, env),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
