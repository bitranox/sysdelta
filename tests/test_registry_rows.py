r"""Registry keys and values in a comparison file, in ``show`` and in ``export``."""

from __future__ import annotations

import csv
import json
from typing import TYPE_CHECKING

import pytest
from registry_factory import key, value, write_registry_snapshot
from snapshot_factory import root_info, write_snapshot

from sysdelta.adapters.cli import cli
from sysdelta.adapters.store.diff import diff_snapshots
from sysdelta.adapters.store.export import export_store
from sysdelta.adapters.store.view import open_store
from sysdelta.application.models import DIFF_COLUMNS, SNAPSHOT_COLUMNS, DiffRequest, RowQuery
from sysdelta.composition import build_testing
from sysdelta.domain.enums import DiffCategory, ExportFormat, IncludeGroup, NoticeCode, SourceKind
from sysdelta.domain.errors import RootMismatchError
from sysdelta.domain.registry import RegistryKeyFailure

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path

    from click.testing import CliRunner

    from sysdelta.application.models import DiffResult
    from sysdelta.domain.registry import RegistryItem

pytestmark = pytest.mark.os_agnostic

SOFTWARE = "HKLM\\SOFTWARE"
#: 2020-01-01 00:00 UTC as a Windows time and in nanoseconds since 1970.
WRITTEN, WRITTEN_NS = 132223104000000000, 1577836800000000000


def _text(text: str) -> bytes:
    return (text + "\0").encode("utf-16-le")


def _rows(path: Path, query: RowQuery | None = None) -> list[Mapping[str, object]]:
    view = open_store(path)
    try:
        return [dict(row) for row in view.rows(query or RowQuery())]
    finally:
        view.close()


def _compare(tmp_path: Path, old: Sequence[RegistryItem], new: Sequence[RegistryItem]) -> tuple[DiffResult, Path]:
    before = write_registry_snapshot(tmp_path / "old.sdsnap", {SOFTWARE: old})
    after = write_registry_snapshot(tmp_path / "new.sdsnap", {SOFTWARE: new}, source_kind=SourceKind.REGISTRY)
    output = tmp_path / "out.sddiff"
    return diff_snapshots(DiffRequest(old=before, new=after, output=output, tool_version="1")), output


def _cells(row: Mapping[str, object], *columns: str) -> tuple[object, ...]:
    return tuple(row[column] for column in columns)


def test_a_snapshot_lists_keys_and_values_with_readable_data(tmp_path: Path) -> None:
    items = [
        key(0, "", last_write=None),
        key(1, "Vendor\\App", last_write=WRITTEN),
        value(1, "Start", b"\2\0\0\0", reg_type=4),
        value(1, "", _text("hello"), reg_type=1),
        value(1, "Big", b"\1" * 9, kept=False),
    ]
    rows = _rows(write_registry_snapshot(tmp_path / "s", {SOFTWARE: items}))

    assert all(list(row) == list(SNAPSHOT_COLUMNS) for row in rows)
    full = SOFTWARE + "\\Vendor\\App"
    assert [_cells(row, "path", "kind", "size", "mtime_ns", "value_name", "value_type", "data") for row in rows] == [
        (SOFTWARE, "key", None, None, None, None, None),
        (full, "key", None, WRITTEN_NS, None, None, None),
        (full, "value", 12, None, "", "REG_SZ", "hello"),
        (full, "value", 9, None, "Big", "REG_BINARY", None),
        (full, "value", 4, None, "Start", "REG_DWORD", "2"),
    ]
    assert [_cells(row, "hash_state", "error") for row in rows[1:3]] == [("not_applicable", None), ("hashed", None)]
    assert all(isinstance(row["content_hash"], str) and len(row["content_hash"]) == 64 for row in rows[2:])


def test_a_snapshot_lists_its_hives_by_label(tmp_path: Path) -> None:
    items = [key(0, "")]
    path = write_registry_snapshot(tmp_path / "s", {"HKLM\\SYSTEM": items, SOFTWARE: items})
    assert [row["root"] for row in _rows(path)] == [SOFTWARE, "HKLM\\SYSTEM"]


@pytest.mark.parametrize(
    ("glob", "names"),
    [
        ("HKLM\\SOFTWARE\\Vendor\\*", ["App"]),
        ("hklm\\software\\vendor\\*", ["App"]),
        ("HKLM/SOFTWARE/Other", ["Other"]),
        ("*", ["", "Other", "App"]),
    ],
)
def test_a_path_glob_ignores_case(tmp_path: Path, glob: str, names: list[str]) -> None:
    items = [key(0, ""), key(1, "Vendor\\App"), key(2, "Other")]
    path = write_registry_snapshot(tmp_path / "s", {SOFTWARE: items})
    found = _rows(path, RowQuery(path_glob=glob))
    assert [str(row["rel_path"]).rpartition("\\")[2] for row in found] == names


def test_a_comparison_holds_both_sides_of_a_changed_value(tmp_path: Path) -> None:
    result, output = _compare(
        tmp_path,
        [key(0, ""), key(1, "App"), value(1, "Mode", _text("old"), reg_type=1), value(1, "Gone")],
        [key(0, ""), key(1, "App", last_write=2), value(1, "Mode", b"\7\0\0\0", reg_type=4), value(1, "Come", b"\5")],
    )
    rows = [row for row in _rows(output) if row["value_name"] is not None]

    assert all(list(row) == list(DIFF_COLUMNS) for row in rows)
    assert {row["path"] for row in rows} == {SOFTWARE + "\\App"}
    columns = ("value_name", "category", "old_kind", "new_kind", "old_type", "new_type", "old_data", "new_data")
    assert [_cells(row, *columns) for row in rows] == [
        ("Come", "added", None, "value", None, "REG_BINARY", None, "hex:05"),
        ("Gone", "deleted", "value", None, "REG_BINARY", None, "hex:31", None),
        ("Mode", "modified", "value", "value", "REG_SZ", "REG_DWORD", "old", "7"),
    ]
    assert _cells(rows[2], "old_size", "new_size") == (8, 4)
    assert rows[2]["old_hash"] != rows[2]["new_hash"]
    assert [root.label for root in result.roots] == [SOFTWARE]
    assert result.notices == ()


def test_a_comparison_gives_the_time_of_a_new_key(tmp_path: Path) -> None:
    _, output = _compare(tmp_path, [key(0, "")], [key(0, ""), key(1, "New", last_write=WRITTEN)])
    (row,) = [row for row in _rows(output) if row["rel_path"] == "New"]
    assert _cells(row, "category", "new_kind", "old_mtime_ns", "new_mtime_ns") == ("added", "key", None, WRITTEN_NS)


def test_a_key_in_another_spelling_keeps_its_earlier_path(tmp_path: Path) -> None:
    _, output = _compare(tmp_path, [key(0, ""), key(1, "APP")], [key(0, ""), key(1, "App", last_write=2)])
    rows = [row for row in _rows(output, RowQuery(all_rows=True)) if row["rel_path"] == "App"]
    assert [row["old_rel_path"] for row in rows] == ["APP"]


def test_equal_registries_give_no_rows(tmp_path: Path) -> None:
    items = [key(0, ""), key(1, "App"), value(1, "n")]
    _, output = _compare(tmp_path, items, items)
    assert _rows(output, RowQuery(all_rows=True)) == []


def test_unread_keys_are_reported_and_what_lies_below_them_is_not_compared(tmp_path: Path) -> None:
    whole = [key(0, ""), key(1, "App"), value(1, "n"), key(2, "App\\Sub"), key(3, "Z")]
    cut = [key(0, ""), key(1, "App"), RegistryKeyFailure(key_no=1, error="Access is denied.", unread=True)]
    result, output = _compare(tmp_path, whole, cut)

    deleted = _rows(output, RowQuery(categories=frozenset({DiffCategory.DELETED})))
    assert [row["rel_path"] for row in deleted] == ["Z"]
    (notice,) = result.notices
    assert notice.code is NoticeCode.REGISTRY_UNREAD
    assert notice.message.startswith("the new snapshot could not read 1 of its registry keys whole")


@pytest.mark.parametrize("files_first", [True, False])
def test_files_and_a_hive_under_one_label_are_refused(tmp_path: Path, files_first: bool) -> None:
    files = write_snapshot(tmp_path / "f.sdsnap", {root_info("data", "/opt/data"): []})
    hive = write_registry_snapshot(tmp_path / "h.sdsnap", {"data": [key(0, "")]})
    old, new = (files, hive) if files_first else (hive, files)
    output = tmp_path / "out.sddiff"
    with pytest.raises(RootMismatchError, match="root data holds files in one snapshot and a registry hive"):
        diff_snapshots(DiffRequest(old=old, new=new, output=output, tool_version="1"))
    assert not output.exists()


def test_an_export_guards_registry_text_in_csv_and_keeps_it_in_json(tmp_path: Path) -> None:
    items = [key(0, ""), value(0, "=name", _text("=1+1"), reg_type=1)]
    source = write_registry_snapshot(tmp_path / "s.sdsnap", {SOFTWARE: items})
    export_store(source, tmp_path / "s.csv", fmt=ExportFormat.CSV, force=False)
    export_store(source, tmp_path / "s.jsonl", fmt=ExportFormat.JSONL, force=False)

    with (tmp_path / "s.csv").open(encoding="utf-8-sig", newline="") as handle:
        table = list(csv.DictReader(handle))
    lines = [json.loads(line) for line in (tmp_path / "s.jsonl").read_text(encoding="utf-8").splitlines()]
    assert (table[1]["value_name"], table[1]["data"]) == ("'=name", "'=1+1")
    assert (lines[1]["value_name"], lines[1]["data"]) == ("=name", "=1+1")


def test_a_changed_registry_value_is_guarded_in_a_csv_of_a_comparison(tmp_path: Path) -> None:
    old = [key(0, ""), value(0, "n", _text("=a"), reg_type=1)]
    _, output = _compare(tmp_path, old, [key(0, ""), value(0, "n", _text("@b"), reg_type=1)])
    export_store(output, tmp_path / "d.csv", fmt=ExportFormat.CSV, force=False)
    with (tmp_path / "d.csv").open(encoding="utf-8-sig", newline="") as handle:
        rows = [row for row in csv.DictReader(handle) if row["value_name"] == "n"]
    assert [(row["old_data"], row["new_data"]) for row in rows] == [("'=a", "'@b")]


def test_show_names_the_value_a_line_is_about(tmp_path: Path, cli_runner: CliRunner) -> None:
    items = [key(0, ""), key(1, "App"), value(1, ""), value(1, "Mode")]
    snapshot = write_registry_snapshot(tmp_path / "s.sdsnap", {SOFTWARE: items})
    after = write_registry_snapshot(tmp_path / "n.sdsnap", {SOFTWARE: [*items, value(1, "Mo\x1bre")]})
    output = tmp_path / "out.sddiff"
    diff_snapshots(DiffRequest(old=snapshot, new=after, output=output, tool_version="1"))

    shown = cli_runner.invoke(cli, ["show", str(snapshot)], obj=build_testing, env={"COLUMNS": "200"})
    changed = cli_runner.invoke(cli, ["show", str(output)], obj=build_testing, env={"COLUMNS": "200"})

    assert (shown.exit_code, changed.exit_code) == (0, 0)
    assert shown.output.splitlines()[1:4] == [
        f"key {SOFTWARE}\\App",
        f"value {SOFTWARE}\\App (Default)",
        f"value {SOFTWARE}\\App Mode",
    ]
    assert changed.output.splitlines()[0] == f"added {SOFTWARE}\\App Mo\\x1bre"


BAM = "ControlSet001\\Services\\bam\\State\\UserSettings"
PYTHON = "C:\\Tools\\python.exe"


@pytest.mark.parametrize("recorded_in", ["old", "new"])
def test_the_last_run_time_of_the_program_that_took_a_snapshot_is_self(tmp_path: Path, recorded_in: str) -> None:
    """Windows notes it once the program ran, so either snapshot can be the one that names the program."""
    names = ("\\Device\\HarddiskVolume3\\tools\\Python.exe", "\\Device\\HarddiskVolume3\\Tools\\other.exe")

    def items(data: bytes, last_write: int) -> list[RegistryItem]:
        return [key(0, f"{BAM}\\S-1-5-18", last_write=last_write), *(value(0, name, data) for name in names)]

    paths = {
        side: write_registry_snapshot(
            tmp_path / f"{side}.sdsnap",
            {"HKLM\\SYSTEM": items(side.encode(), number)},
            self_programs=(PYTHON,) if side == recorded_in else (),
        )
        for number, side in enumerate(("old", "new"), start=1)
    }
    output = tmp_path / "out.sddiff"
    result = diff_snapshots(DiffRequest(old=paths["old"], new=paths["new"], output=output, tool_version="1"))
    everything = RowQuery(include=frozenset(IncludeGroup))
    assert [_cells(row, "value_name", "category") for row in _rows(output, everything)] == [
        (None, "metadata"),
        (names[1], "modified"),
        (names[0], "self"),
    ]
    assert result.tally[DiffCategory.SELF, False, False] == 1
