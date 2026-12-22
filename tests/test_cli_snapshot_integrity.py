"""A damaged snapshot is refused with one ``StoreFormatError``, by every command that reads it.

Two kinds of damage: an entry row whose root has no ``roots`` row (it would otherwise drop out
of the listing, the export and the diff without a word), and an entry row holding a value it
cannot hold (the refusal must be the one ``Error:`` line, with no traceback after it).
"""

from __future__ import annotations

import json
import sqlite3
from typing import TYPE_CHECKING

import pytest
from isolated_cli import run_isolated_cli
from snapshot_factory import root_info, write_snapshot

from sysdelta.adapters import cli as cli_mod
from sysdelta.adapters.store.snapshot import open_snapshot
from sysdelta.composition import build_testing
from sysdelta.domain.enums import EntryKind
from sysdelta.domain.errors import StoreFormatError
from sysdelta.domain.records import FileRecord

if TYPE_CHECKING:
    from pathlib import Path

    from click.testing import CliRunner

_LABELS = ("a", "b", "c")


def _records() -> list[FileRecord]:
    return [
        FileRecord(rel_path=".", kind=EntryKind.DIR, mtime_ns=10, atime_ns=10),
        FileRecord(rel_path="f.txt", kind=EntryKind.FILE, size=1, mtime_ns=10, atime_ns=10),
    ]


def _snapshot(path: Path) -> Path:
    """Three roots, ``root_id`` 1, 2 and 3 in label order, two entries each."""
    return write_snapshot(path, {root_info(label, f"/opt/{label}"): _records() for label in _LABELS})


def _run_sql(path: Path, sql: str, parameters: tuple[object, ...] = ()) -> None:
    connection = sqlite3.connect(path)
    try:
        with connection:
            assert connection.execute(sql, parameters).rowcount > 0
    finally:
        connection.close()


def _argv(command: str, damaged: Path, tmp_path: Path) -> list[str]:
    """The command line that makes *command* read every entry row of *damaged*."""
    if command == "diff":
        return ["diff", str(damaged), str(_snapshot(tmp_path / "other.sdsnap")), "-o", str(tmp_path / "d.sddiff")]
    if command == "export":
        return ["export", str(damaged), "--format", "jsonl", "-o", str(tmp_path / "rows.jsonl")]
    return ["show", str(damaged)]


@pytest.mark.os_agnostic
@pytest.mark.parametrize("command", ["show", "export", "diff"])
@pytest.mark.parametrize("missing", _LABELS, ids=["first-root", "middle-root", "last-root"])
def test_entry_rows_of_a_root_with_no_roots_row_are_refused(
    cli_runner: CliRunner, tmp_path: Path, command: str, missing: str
) -> None:
    damaged = _snapshot(tmp_path / "s.sdsnap")
    _run_sql(damaged, "DELETE FROM roots WHERE label = ?", (missing,))

    result = cli_runner.invoke(cli_mod.cli, [*_argv(command, damaged, tmp_path), "--json"], obj=build_testing)

    assert result.exit_code == 1, result.output
    document = json.loads(result.stdout)
    assert document["ok"] is False
    assert document["error"]["type"] == "StoreFormatError"
    root_id = _LABELS.index(missing) + 1
    assert document["error"]["message"] == f"{damaged}: invalid entry row: root_id {root_id} has no roots row"


@pytest.mark.os_agnostic
def test_reading_the_entries_alone_refuses_an_entry_of_a_root_with_no_roots_row(tmp_path: Path) -> None:
    damaged = _snapshot(tmp_path / "s.sdsnap")
    _run_sql(damaged, "DELETE FROM roots WHERE label = 'b'")

    with open_snapshot(damaged) as reader, pytest.raises(StoreFormatError) as caught:
        list(reader.files())

    assert str(caught.value) == f"{damaged}: invalid entry row: root_id 2 has no roots row"


@pytest.mark.os_agnostic
@pytest.mark.parametrize("command", ["show", "export", "diff"])
def test_a_malformed_entry_row_is_one_error_line_and_nothing_else(tmp_path: Path, command: str) -> None:
    damaged = _snapshot(tmp_path / "s.sdsnap")
    _run_sql(damaged, "UPDATE files SET kind = 'bogus' WHERE rel_path = 'f.txt' AND root_id = 1")

    # A subprocess: the traceback this guards against is printed when the interpreter finalizes
    # a leftover cursor generator, after the command has returned.
    result = run_isolated_cli(tmp_path, *_argv(command, damaged, tmp_path))

    assert result.returncode == 1, result.stderr
    assert result.stderr.splitlines() == [
        f"Error: {damaged}: invalid entry row: 'bogus' is not a valid EntryKind",
    ]
