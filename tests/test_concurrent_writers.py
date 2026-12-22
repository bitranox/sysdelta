"""Two ``python -m sysdelta`` processes writing the same output at the same time.

Each writer works on a partial file of its own and renames it onto the output at the end, so
with ``--force`` whichever finishes last wins and the output is always one complete store. The
argv lists are literals with paths relative to the working directory: ruff's S603 accepts a
subprocess argv only when every element is a literal or ``sys.executable``.
"""

from __future__ import annotations

import json
import subprocess
import sys
from typing import TYPE_CHECKING

import pytest

from sysdelta.adapters.store.snapshot import PARTIAL_SUFFIX
from sysdelta.adapters.store.view import open_store

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

#: Rounds per pairing: the overlap depends on scheduling, so one round can miss it.
ROUNDS = 3
#: Files in the larger tree, so one writer is still busy while the other finishes.
BIG_TREE_FILES = 400


def _snap_big(cwd: Path) -> subprocess.Popen[str]:
    return subprocess.Popen(
        [sys.executable, "-m", "sysdelta", "snap", "-o", "out.store", "--path", "big", "--force", "--json"],
        cwd=cwd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        encoding="utf-8",
        errors="replace",
    )


def _snap_small(cwd: Path) -> subprocess.Popen[str]:
    return subprocess.Popen(
        [sys.executable, "-m", "sysdelta", "snap", "-o", "out.store", "--path", "small", "--force", "--json"],
        cwd=cwd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        encoding="utf-8",
        errors="replace",
    )


def _diff(cwd: Path) -> subprocess.Popen[str]:
    return subprocess.Popen(
        [sys.executable, "-m", "sysdelta", "diff", "a.sdsnap", "b.sdsnap", "-o", "out.store", "--force", "--json"],
        cwd=cwd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        encoding="utf-8",
        errors="replace",
    )


def _snap_input(cwd: Path, name: str) -> None:
    done = subprocess.run(
        [sys.executable, "-m", "sysdelta", "snap", "-o", "in.sdsnap", "--path", "small", "--json"],
        cwd=cwd,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    assert done.returncode == 0, done.stderr
    (cwd / "in.sdsnap").replace(cwd / name)


def _prepare(cwd: Path) -> None:
    big = cwd / "big"
    big.mkdir()
    for number in range(BIG_TREE_FILES):
        (big / f"f{number:04d}.txt").write_text(f"{number}\n", encoding="utf-8")
    (cwd / "small").mkdir()
    (cwd / "small" / "one.txt").write_text("one\n", encoding="utf-8")
    _snap_input(cwd, "a.sdsnap")
    _snap_input(cwd, "b.sdsnap")


def _finish(process: subprocess.Popen[str]) -> int:
    stdout, stderr = process.communicate(timeout=300)
    if process.returncode == 0:
        assert json.loads(stdout)["ok"] is True
    else:
        # A clean failure still answers with its envelope.
        assert process.returncode == 1, stderr
        assert json.loads(stdout)["ok"] is False
    return process.returncode


def _assert_one_valid_store(cwd: Path, codes: list[int]) -> None:
    assert 0 in codes, codes
    view = open_store(cwd / "out.store")
    view.close()
    assert sorted(path.name for path in cwd.glob("*" + PARTIAL_SUFFIX)) == []


@pytest.mark.os_agnostic
@pytest.mark.parametrize("second", [_snap_small, _diff], ids=["snap-vs-snap", "snap-vs-diff"])
def test_two_processes_writing_one_output_leave_one_valid_store(
    tmp_path: Path, second: Callable[[Path], subprocess.Popen[str]]
) -> None:
    _prepare(tmp_path)
    for _ in range(ROUNDS):
        first_process = _snap_big(tmp_path)
        second_process = second(tmp_path)
        codes = [_finish(first_process), _finish(second_process)]
        _assert_one_valid_store(tmp_path, codes)
