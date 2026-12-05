"""Measure the peak resident memory of one command, apart from the test process that asks.

A child's ``ru_maxrss`` starts at the resident size of the process that forked it, so a command
started straight from a large pytest worker reports the worker's size (measured: 310 MiB for a
child of a 300 MiB parent, 10.5 MiB for the same child started by a small launcher). The command
is therefore started by a small launcher interpreter, which reaps it with ``os.wait4`` and prints
the exit code and the peak it reported.

The launcher program is a literal element of the launcher's argv and the measured command reaches
it as JSON in an environment variable: ruff's S603 accepts a subprocess argv only when every
element is a literal or ``sys.executable``, and a command spliced in from a parameter is what it
flags. Imported by bare name (``pythonpath`` in pyproject puts ``tests/`` on ``sys.path``).
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from collections.abc import Sequence

__all__ = ["run_and_measure"]

#: The environment variable that carries the measured command, a JSON list of strings, to the
#: launcher. The launcher program spells the name out again: it is a literal, it cannot import it.
ARGV_VARIABLE = "SYSDELTA_RSS_PROBE_ARGV"

#: ``ru_maxrss`` is KiB on Linux and the other BSDs, bytes on macOS.
_KIB = 1024


def _launcher_env(argv: Sequence[str]) -> dict[str, str]:
    return {**os.environ, ARGV_VARIABLE: json.dumps(list(argv))}


def _to_bytes(maxrss: int) -> int:
    if sys.platform == "darwin":
        return maxrss
    return maxrss * _KIB


def run_and_measure(argv: Sequence[str]) -> tuple[int, int]:
    """Run ``argv`` through a small launcher and return its exit code and peak RSS in bytes.

    The command's stdout and stderr are discarded; only the launcher's one JSON line is read.

    Args:
        argv: The command to run, its program first.

    Returns:
        ``(exit_code, peak_rss_bytes)`` of the command, not of the launcher or the caller.

    Raises:
        AssertionError: The launcher itself failed or printed something other than its verdict.
    """
    if sys.platform == "win32":
        pytest.skip("os.wait4, which reports a child's peak RSS, does not exist on Windows")
    completed = subprocess.run(
        [
            sys.executable,
            "-I",
            "-c",
            """
import json
import os
import subprocess

argv = json.loads(os.environ["SYSDELTA_RSS_PROBE_ARGV"])
child = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
_, status, usage = os.wait4(child.pid, 0)
child.returncode = os.waitstatus_to_exitcode(status)
print(json.dumps({"exit": child.returncode, "maxrss": usage.ru_maxrss}))
""",
        ],
        env=_launcher_env(argv),
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    verdict = json.loads(completed.stdout)
    return int(verdict["exit"]), _to_bytes(int(verdict["maxrss"]))
