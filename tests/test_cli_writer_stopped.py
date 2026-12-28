"""``snap``, ``diff`` and ``export`` leave no unfinished file behind when they are told to stop."""

from __future__ import annotations

import signal
from pathlib import Path
from typing import TYPE_CHECKING, Final

import pytest
from snapshot_factory import root_info, write_snapshot
from stopping import STOPS, hangup, stop, waiting_run

from sysdelta.domain.enums import EntryKind
from sysdelta.domain.records import FileRecord

if TYPE_CHECKING:
    from collections.abc import Callable

_PROGRAM: Final = Path(__file__).with_name("writer_that_waits.py")


def _snapshot(path: Path) -> str:
    records = [FileRecord(rel_path=".", kind=EntryKind.DIR, mtime_ns=10, atime_ns=10)]
    write_snapshot(path, {root_info("data", "/opt/data"): records})
    return str(path)


def _snap(inputs: Path, output: str) -> list[str]:
    (inputs / "a.txt").write_bytes(b"alpha\n")
    return ["snap", "--path", str(inputs), "-o", output]


def _diff(inputs: Path, output: str) -> list[str]:
    return ["diff", _snapshot(inputs / "old.sdsnap"), _snapshot(inputs / "new.sdsnap"), "-o", output]


def _export(inputs: Path, output: str) -> list[str]:
    return ["export", _snapshot(inputs / "old.sdsnap"), "--format", "csv", "-o", output]


@pytest.mark.os_agnostic
@pytest.mark.parametrize("command", [_snap, _diff, _export])
@pytest.mark.parametrize("stage", ["writing", "placing"])
@pytest.mark.parametrize(("name", "code"), STOPS)
def test_a_stopped_command_leaves_no_file(
    tmp_path: Path, command: Callable[[Path, str], list[str]], stage: str, name: str, code: int
) -> None:
    inputs, results = tmp_path / "inputs", tmp_path / "results"
    inputs.mkdir()
    results.mkdir()
    args = command(inputs, str(results / "out"))
    with hangup(signal.SIG_DFL), waiting_run(tmp_path, _PROGRAM, stage, str(results), *args, env={}) as child:
        before = [path.suffix for path in results.iterdir()]
        output, errors = stop(child, name)

    assert before == [".partial"]
    assert (child.returncode, output, list(results.iterdir())) == (code, "", []), errors
    assert "Error:" not in errors
    assert "Traceback" not in errors
