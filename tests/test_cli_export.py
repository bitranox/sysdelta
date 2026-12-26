"""The ``export`` command, driven through the real CLI on stores the production writers built."""

from __future__ import annotations

import csv
import dataclasses
import json
import os
import secrets
import sqlite3
import stat
import sys
from typing import TYPE_CHECKING, Any, cast

import pytest
from cli_text import flat
from lib_layered_config import Config, ConfigError
from procmon_result import Change, damage, write_result, written_by
from snapshot_factory import root_info, write_snapshot

from sysdelta.adapters import cli as cli_mod
from sysdelta.adapters.store.diff import diff_snapshots
from sysdelta.adapters.store.export import export_store
from sysdelta.adapters.store.snapshot import PARTIAL_SUFFIX
from sysdelta.adapters.store.view import open_store
from sysdelta.application.models import DIFF_COLUMNS, PROCMON_COLUMNS, SNAPSHOT_COLUMNS, DiffRequest, Notice, RowQuery
from sysdelta.composition import build_testing
from sysdelta.domain.enums import EntryKind, ExportFormat, NoticeCode, StoreKind
from sysdelta.domain.errors import OutputExistsError, StoreAccessError
from sysdelta.domain.procmon import LogProcess
from sysdelta.domain.records import FileRecord

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from click.testing import CliRunner, Result

    from sysdelta.composition import AppServices

ROOT = "/opt/data"
BOM = b"\xef\xbb\xbf"


def _file(rel_path: str, **fields: Any) -> FileRecord:
    values: dict[str, Any] = {"kind": EntryKind.FILE, "size": 1, "mtime_ns": 10, "atime_ns": 10}
    values.update(fields)
    return FileRecord(rel_path=rel_path, **values)


def _dir(rel_path: str) -> FileRecord:
    return FileRecord(rel_path=rel_path, kind=EntryKind.DIR, mtime_ns=10, atime_ns=10)


def _snapshot(path: Path, records: Sequence[FileRecord], **kwargs: Any) -> Path:
    return write_snapshot(path, {root_info("data", ROOT): records}, **kwargs)


@pytest.fixture
def snapshot(tmp_path: Path) -> Path:
    return _snapshot(tmp_path / "s.sdsnap", [_dir("."), _file("a.txt", owner="alice"), _file("sub/b.txt")])


@pytest.fixture
def diff(tmp_path: Path) -> Path:
    """``added.txt`` added, ``mod.txt`` modified, ``noisy.txt`` noise only, ``before.sdsnap`` self."""
    old = _snapshot(
        tmp_path / "old.sdsnap",
        [_dir("."), _file("mod.txt"), _file("noisy.txt")],
        outputs={"data": "before.sdsnap"},
    )
    new = _snapshot(
        tmp_path / "new.sdsnap",
        [
            _dir("."),
            _file("mod.txt", size=2, mtime_ns=20),
            _file("noisy.txt", atime_ns=99),
            _file("added.txt"),
            _file("before.sdsnap"),
        ],
    )
    output = tmp_path / "out.sddiff"
    diff_snapshots(DiffRequest(old=old, new=new, output=output, tool_version="0.0.0"))
    return output


def _export(runner: CliRunner, *args: str, obj: Any = build_testing) -> Result:
    return runner.invoke(cli_mod.cli, ["export", *args], obj=obj)


def _view_rows(path: Path) -> list[dict[str, object]]:
    view = open_store(path)
    try:
        return [dict(row) for row in view.rows(RowQuery(all_rows=True))]
    finally:
        view.close()


def _csv_text(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, list):
        # The view decodes ``changed`` into a list of str.
        return ";".join(str(item) for item in cast("list[object]", value))
    return str(value)


def _read_csv(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    data = path.read_bytes()
    assert data.endswith(b"\n")
    return [json.loads(line) for line in data.decode("utf-8").split("\n")[:-1]]


@pytest.mark.os_agnostic
def test_an_empty_output_is_a_usage_error_naming_the_option(
    cli_runner: CliRunner, snapshot: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # os.path.abspath("") is the working directory, so an empty -o was refused only later, as
    # "the output path is a directory" with exit 1.
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    monkeypatch.chdir(cwd)

    result = _export(cli_runner, str(snapshot), "--format", "csv", "-o", "")

    assert result.exit_code == 2, result.output
    assert '-o/--output "": the path is empty' in flat(result.stderr)
    assert result.stdout == ""
    assert list(cwd.iterdir()) == []


@pytest.mark.os_agnostic
@pytest.mark.parametrize(("fixture", "columns"), [("snapshot", SNAPSHOT_COLUMNS), ("diff", DIFF_COLUMNS)])
def test_csv_starts_with_a_bom_and_the_pinned_header(
    cli_runner: CliRunner, request: pytest.FixtureRequest, tmp_path: Path, fixture: str, columns: tuple[str, ...]
) -> None:
    source: Path = request.getfixturevalue(fixture)
    output = tmp_path / "out.csv"

    result = _export(cli_runner, str(source), "--format", "csv", "-o", str(output))

    data = output.read_bytes()
    assert result.exit_code == 0, result.output
    assert data[:3] == BOM
    header = data[3:].split(b"\r\n", 1)[0].decode("utf-8")
    assert tuple(header.split(",")) == columns


@pytest.mark.os_agnostic
def test_csv_records_end_with_crlf(cli_runner: CliRunner, snapshot: Path, tmp_path: Path) -> None:
    output = tmp_path / "out.csv"

    result = _export(cli_runner, str(snapshot), "--format", "csv", "-o", str(output))

    data = output.read_bytes()
    assert result.exit_code == 0, result.output
    assert data.endswith(b"\r\n")
    assert data.count(b"\r\n") == 4
    assert data.count(b"\n") == 4


@pytest.mark.os_agnostic
@pytest.mark.parametrize(("fixture", "columns"), [("snapshot", SNAPSHOT_COLUMNS), ("diff", DIFF_COLUMNS)])
def test_csv_round_trips_through_the_csv_module(
    cli_runner: CliRunner, request: pytest.FixtureRequest, tmp_path: Path, fixture: str, columns: tuple[str, ...]
) -> None:
    source: Path = request.getfixturevalue(fixture)
    output = tmp_path / "out.csv"

    result = _export(cli_runner, str(source), "--format", "csv", "-o", str(output))

    expected = [{column: _csv_text(row[column]) for column in columns} for row in _view_rows(source)]
    assert result.exit_code == 0, result.output
    assert _read_csv(output) == expected
    assert len(expected) >= 3


@pytest.mark.os_agnostic
def test_csv_round_trip_joins_changed_with_semicolons(cli_runner: CliRunner, diff: Path, tmp_path: Path) -> None:
    output = tmp_path / "out.csv"

    _export(cli_runner, str(diff), "--format", "csv", "-o", str(output))

    changed = {row["rel_path"]: row["changed"] for row in _read_csv(output)}
    assert changed["mod.txt"] == "mtime_ns;size"
    assert changed["added.txt"] == ""


@pytest.mark.os_agnostic
@pytest.mark.parametrize("prefix", ["=", "+", "-", "@", "\t", "\r"], ids=["eq", "plus", "minus", "at", "tab", "cr"])
def test_csv_neutralises_a_formula_like_name(cli_runner: CliRunner, tmp_path: Path, prefix: str) -> None:
    name = prefix + "cmd"
    source = _snapshot(tmp_path / "s.sdsnap", [_file(name, mtime_ns=-5, owner="-root", error="@x")])
    output = tmp_path / "out.csv"

    result = _export(cli_runner, str(source), "--format", "csv", "-o", str(output))

    (row,) = _read_csv(output)
    assert result.exit_code == 0, result.output
    assert row["rel_path"] == "'" + name
    assert (row["owner"], row["error"]) == ("'-root", "'@x")
    assert row["mtime_ns"] == "-5"
    assert row["path"] == f"{ROOT}/{name}"


@pytest.mark.os_agnostic
def test_jsonl_has_no_bom_one_object_per_line_and_real_types(cli_runner: CliRunner, diff: Path, tmp_path: Path) -> None:
    name = "caf" + chr(0xE9) + ".txt"
    source = _snapshot(tmp_path / "s.sdsnap", [_dir("."), _file(name)])
    snap_out = tmp_path / "snap.jsonl"
    diff_out = tmp_path / "diff.jsonl"

    snap_result = _export(cli_runner, str(source), "--format", "jsonl", "-o", str(snap_out))
    diff_result = _export(cli_runner, str(diff), "--format", "jsonl", "-o", str(diff_out))

    assert (snap_result.exit_code, diff_result.exit_code) == (0, 0), snap_result.output + diff_result.output
    raw = snap_out.read_bytes()
    assert not raw.startswith(BOM)
    assert b"\r" not in raw
    assert name.encode("utf-8") in raw
    assert b"\\u00e9" not in raw
    snap_rows = _read_jsonl(snap_out)
    diff_rows = _read_jsonl(diff_out)
    assert all(list(row) == list(SNAPSHOT_COLUMNS) for row in snap_rows)
    assert all(list(row) == list(DIFF_COLUMNS) for row in diff_rows)
    assert snap_rows == _view_rows(source)
    assert diff_rows == _view_rows(diff)
    assert snap_rows[0]["owner"] is None
    assert b'"owner": null' in raw
    modified = next(row for row in diff_rows if row["rel_path"] == "mod.txt")
    assert modified["changed"] == ["mtime_ns", "size"]
    assert (modified["old_size"], modified["new_size"]) == (1, 2)


@pytest.mark.os_agnostic
def test_jsonl_does_not_prefix_formula_like_names(cli_runner: CliRunner, tmp_path: Path) -> None:
    source = _snapshot(tmp_path / "s.sdsnap", [_file("=cmd", owner="-root")])
    output = tmp_path / "out.jsonl"

    result = _export(cli_runner, str(source), "--format", "jsonl", "-o", str(output))

    (row,) = _read_jsonl(output)
    assert result.exit_code == 0, result.output
    assert (row["rel_path"], row["owner"]) == ("=cmd", "-root")


@pytest.mark.os_agnostic
@pytest.mark.parametrize("fmt", ["csv", "jsonl"])
def test_hidden_rows_are_exported(cli_runner: CliRunner, diff: Path, tmp_path: Path, fmt: str) -> None:
    output = tmp_path / f"out.{fmt}"

    result = _export(cli_runner, str(diff), "--format", fmt, "-o", str(output))

    rows = _read_csv(output) if fmt == "csv" else _read_jsonl(output)
    categories = {row["rel_path"]: row["category"] for row in rows}
    assert result.exit_code == 0, result.output
    assert categories["before.sdsnap"] == "self"
    assert categories["noisy.txt"] == "metadata"
    assert len(rows) == len(_view_rows(diff))


@pytest.mark.os_agnostic
def test_text_content_is_never_exported(cli_runner: CliRunner, tmp_path: Path) -> None:
    marker = secrets.token_hex(16)
    tree = tmp_path / "tree"
    tree.mkdir()
    # write_bytes, not write_text: text mode writes CRLF on Windows, and the stored text is the file's bytes.
    (tree / "kept.txt").write_bytes(f"before {marker} after\n".encode())
    source = tmp_path / "s.sdsnap"
    snap = cli_runner.invoke(
        cli_mod.cli, ["snap", "-o", str(source), "--path", str(tree), "--keep-text-under", "1K"], obj=build_testing
    )
    assert snap.exit_code == 0, snap.output
    connection = sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)
    try:
        kept = [text for (text,) in connection.execute("SELECT text_content FROM files WHERE rel_path = 'kept.txt'")]
    finally:
        connection.close()
    assert kept == [f"before {marker} after\n"]

    for fmt in ("csv", "jsonl"):
        output = tmp_path / f"out.{fmt}"
        result = _export(cli_runner, str(source), "--format", fmt, "-o", str(output))
        assert result.exit_code == 0, result.output
        data = output.read_bytes()
        assert b"kept.txt" in data
        assert marker.encode("ascii") not in data


@pytest.mark.os_agnostic
def test_export_runs_when_the_configuration_cannot_be_loaded(
    cli_runner: CliRunner, snapshot: Path, tmp_path: Path
) -> None:
    def get_config(**_kwargs: Any) -> Config:
        raise ConfigError("Invalid TOML in /etc/xdg/app/config.toml")

    def factory() -> AppServices:
        return dataclasses.replace(build_testing(), get_config=get_config)

    output = tmp_path / "out.csv"
    result = _export(cli_runner, str(snapshot), "--format", "csv", "-o", str(output), obj=factory)

    assert result.exit_code == 0, result.output
    assert output.is_file()


@pytest.mark.os_agnostic
def test_a_directory_argument_is_a_usage_error(cli_runner: CliRunner, tmp_path: Path) -> None:
    result = _export(cli_runner, str(tmp_path), "--format", "csv", "-o", str(tmp_path / "out.csv"))

    assert result.exit_code == 2, result.output
    assert "directory" in result.stderr
    assert not (tmp_path / "out.csv").exists()


@pytest.mark.os_agnostic
@pytest.mark.parametrize("as_json", [False, True], ids=["human", "json"])
def test_an_existing_output_exits_1_and_is_unchanged(
    cli_runner: CliRunner, snapshot: Path, tmp_path: Path, as_json: bool
) -> None:
    output = tmp_path / "out.csv"
    output.write_bytes(b"keep me")

    result = _export(cli_runner, str(snapshot), "--format", "csv", "-o", str(output), *(["--json"] if as_json else []))

    assert result.exit_code == 1, result.output
    assert output.read_bytes() == b"keep me"
    if as_json:
        envelope = json.loads(result.stdout)
        error_type = envelope["error"]["type"]
        assert (envelope["ok"], envelope["command"], error_type) == (False, "export", "OutputExistsError")
    else:
        assert result.stderr.startswith("Error: ")
        assert "--force" in result.stderr


@pytest.mark.os_agnostic
def test_force_overwrites(cli_runner: CliRunner, snapshot: Path, tmp_path: Path) -> None:
    output = tmp_path / "out.jsonl"
    output.write_bytes(b"old content\n")

    result = _export(cli_runner, str(snapshot), "--format", "jsonl", "-o", str(output), "--force")

    assert result.exit_code == 0, result.output
    assert len(_read_jsonl(output)) == 3
    assert list(output.parent.glob(output.name + ".*" + PARTIAL_SUFFIX)) == []


@pytest.mark.os_agnostic
def test_a_missing_format_is_a_usage_error(cli_runner: CliRunner, snapshot: Path, tmp_path: Path) -> None:
    result = _export(cli_runner, str(snapshot), "-o", str(tmp_path / "out.csv"), "--json")

    assert result.exit_code == 2, result.output
    assert "--format" in result.stderr
    assert result.stdout == ""


@pytest.mark.os_agnostic
def test_an_unknown_format_is_a_usage_error(cli_runner: CliRunner, snapshot: Path, tmp_path: Path) -> None:
    result = _export(cli_runner, str(snapshot), "--format", "xlsx", "-o", str(tmp_path / "out.xlsx"))

    assert result.exit_code == 2, result.output
    assert "xlsx" in result.stderr
    assert not (tmp_path / "out.xlsx").exists()


@pytest.mark.os_agnostic
def test_a_missing_output_is_a_usage_error(cli_runner: CliRunner, snapshot: Path) -> None:
    result = _export(cli_runner, str(snapshot), "--format", "csv")

    assert result.exit_code == 2, result.output
    assert "--output" in result.stderr or "-o" in result.stderr


@pytest.mark.os_agnostic
@pytest.mark.parametrize(("fixture", "rows"), [("snapshot", 3), ("diff", 4)])
def test_export_json_reports_the_row_count(
    cli_runner: CliRunner, request: pytest.FixtureRequest, tmp_path: Path, fixture: str, rows: int
) -> None:
    source: Path = request.getfixturevalue(fixture)
    output = tmp_path / "out.csv"

    result = _export(cli_runner, str(source), "--format", "csv", "-o", str(output), "--json")

    envelope = json.loads(result.stdout)
    assert result.exit_code == 0, result.output
    assert (envelope["ok"], envelope["command"], envelope["warnings"]) == (True, "export", [])
    assert envelope["data"] == {"output": str(output), "format": "csv", "kind": fixture, "rows": rows}
    assert len(_read_csv(output)) == rows


@pytest.mark.os_agnostic
def test_export_human_reports_the_row_count(cli_runner: CliRunner, snapshot: Path, tmp_path: Path) -> None:
    output = tmp_path / "out.jsonl"

    result = _export(cli_runner, str(snapshot), "--format", "jsonl", "-o", str(output))

    assert result.exit_code == 0, result.output
    assert result.stdout == f"Exported 3 rows to {output}\n"


@pytest.mark.os_agnostic
def test_a_relative_output_is_made_absolute(
    cli_runner: CliRunner, snapshot: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)

    result = _export(cli_runner, str(snapshot), "--format", "csv", "-o", "rel.csv", "--json")

    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["data"]["output"] == str(tmp_path / "rel.csv")


@pytest.mark.os_agnostic
@pytest.mark.parametrize("as_json", [False, True], ids=["human", "json"])
def test_a_non_store_file_exits_1_and_writes_nothing(cli_runner: CliRunner, tmp_path: Path, as_json: bool) -> None:
    source = tmp_path / "notes.sdsnap"
    source.write_text("plain text, not a database\n" * 40, encoding="utf-8")
    output = tmp_path / "out.csv"

    result = _export(cli_runner, str(source), "--format", "csv", "-o", str(output), *(["--json"] if as_json else []))

    assert result.exit_code == 1, result.output
    assert sorted(entry.name for entry in tmp_path.iterdir()) == ["notes.sdsnap"]
    if as_json:
        assert json.loads(result.stdout)["error"]["type"] == "StoreFormatError"
    else:
        assert "not a sysdelta store" in result.stderr


@pytest.mark.os_agnostic
def test_a_failure_mid_stream_leaves_no_output_and_no_partial(
    cli_runner: CliRunner, diff: Path, tmp_path: Path
) -> None:
    connection = sqlite3.connect(diff)
    connection.execute("UPDATE changes SET changed = 'not json' WHERE rel_path = 'noisy.txt'")
    connection.commit()
    connection.close()
    output = tmp_path / "out.csv"

    result = _export(cli_runner, str(diff), "--format", "csv", "-o", str(output), "--json")

    envelope = json.loads(result.stdout)
    assert result.exit_code == 1, result.output
    assert (envelope["ok"], envelope["error"]["type"]) == (False, "StoreFormatError")
    assert not output.exists()
    assert list(output.parent.glob(output.name + ".*" + PARTIAL_SUFFIX)) == []


@pytest.mark.os_agnostic
@pytest.mark.parametrize("fmt", ["csv", "jsonl"])
def test_a_change_row_of_a_missing_root_is_refused(cli_runner: CliRunner, diff: Path, tmp_path: Path, fmt: str) -> None:
    """Rows whose root has no ``roots`` row are refused, never left out of the export."""
    connection = sqlite3.connect(diff)
    connection.execute("DELETE FROM roots WHERE label = 'data'")
    connection.commit()
    connection.close()
    output = tmp_path / f"out.{fmt}"

    result = _export(cli_runner, str(diff), "--format", fmt, "-o", str(output), "--json")

    envelope = json.loads(result.stdout)
    assert result.exit_code == 1, result.output
    assert (envelope["ok"], envelope["error"]["type"]) == (False, "StoreFormatError")
    assert "root 'data' has no roots row" in envelope["error"]["message"]
    assert not output.exists()
    assert list(output.parent.glob(output.name + ".*" + PARTIAL_SUFFIX)) == []


@pytest.mark.os_agnostic
@pytest.mark.parametrize("fmt", ["csv", "jsonl"])
def test_a_damaged_diff_column_exits_1_naming_the_column(
    cli_runner: CliRunner, diff: Path, tmp_path: Path, fmt: str
) -> None:
    connection = sqlite3.connect(diff)
    connection.execute("UPDATE changes SET new_kind = 'bogus', new_size = 'x' WHERE rel_path = 'mod.txt'")
    connection.commit()
    connection.close()
    output = tmp_path / f"out.{fmt}"

    result = _export(cli_runner, str(diff), "--format", fmt, "-o", str(output))

    assert result.exit_code == 1, result.output
    assert "invalid change row: new_kind" in result.stderr
    assert not output.exists()


# The store function itself: the output refusals the CLI cannot reach through click.


@pytest.mark.os_agnostic
@pytest.mark.parametrize("force", [False, True])
def test_an_output_that_is_a_directory_is_refused(snapshot: Path, tmp_path: Path, force: bool) -> None:
    output = tmp_path / "out.csv"
    output.mkdir()

    with pytest.raises(StoreAccessError, match="is a directory"):
        export_store(snapshot, output, fmt=ExportFormat.CSV, force=force)


@pytest.mark.os_posix
@pytest.mark.parametrize("force", [False, True])
def test_an_output_that_is_not_a_regular_file_is_refused(snapshot: Path, tmp_path: Path, force: bool) -> None:
    output = tmp_path / "out.csv"
    if sys.platform != "win32":
        os.mkfifo(output)

    with pytest.raises(StoreAccessError, match="not a regular file"):
        export_store(snapshot, output, fmt=ExportFormat.CSV, force=force)

    assert stat.S_ISFIFO(output.stat().st_mode)


@pytest.mark.os_agnostic
def test_an_existing_output_without_force_is_refused(snapshot: Path, tmp_path: Path) -> None:
    output = tmp_path / "out.csv"
    output.write_bytes(b"keep")

    with pytest.raises(OutputExistsError):
        export_store(snapshot, output, fmt=ExportFormat.CSV, force=False)

    assert output.read_bytes() == b"keep"


@pytest.mark.os_agnostic
def test_an_output_that_is_the_source_is_refused_even_with_force(snapshot: Path) -> None:
    before = snapshot.read_bytes()

    with pytest.raises(StoreAccessError, match="is the input"):
        export_store(snapshot, snapshot, fmt=ExportFormat.JSONL, force=True)

    assert snapshot.read_bytes() == before


@pytest.mark.os_posix
@pytest.mark.parametrize("fmt", list(ExportFormat))
def test_the_written_export_is_private(snapshot: Path, tmp_path: Path, fmt: ExportFormat) -> None:
    output = tmp_path / f"out.{fmt.value}"

    export_store(snapshot, output, fmt=fmt, force=False)

    assert stat.S_IMODE(output.stat().st_mode) == 0o600


@pytest.mark.os_agnostic
def test_the_store_function_reports_kind_format_and_rows(diff: Path, tmp_path: Path) -> None:
    output = tmp_path / "out.jsonl"

    result = export_store(diff, output, fmt=ExportFormat.JSONL, force=False)

    assert (result.output, result.kind, result.fmt, result.rows) == (output, StoreKind.DIFF, ExportFormat.JSONL, 4)


@pytest.mark.os_agnostic
def test_a_renamed_entry_is_exported_with_its_old_path(cli_runner: CliRunner, tmp_path: Path) -> None:
    """The CSV writes the old path like every other name: a formula-like one gets the apostrophe."""
    info = root_info("data", ROOT, case_insensitive=True)
    old = write_snapshot(tmp_path / "a.sdsnap", {info: [_file("=Old"), _file("same")]})
    new = write_snapshot(tmp_path / "b.sdsnap", {info: [_file("=old"), _file("same", size=2)]})
    diff = tmp_path / "d.sddiff"
    diff_snapshots(DiffRequest(old=old, new=new, output=diff, tool_version="0.0.0"))
    csv_out, jsonl_out = tmp_path / "out.csv", tmp_path / "out.jsonl"

    results = [
        _export(cli_runner, str(diff), "--format", "csv", "-o", str(csv_out)),
        _export(cli_runner, str(diff), "--format", "jsonl", "-o", str(jsonl_out)),
    ]

    assert [result.exit_code for result in results] == [0, 0], [result.output for result in results]
    with csv_out.open(encoding="utf-8-sig", newline="") as handle:
        assert [row["old_rel_path"] for row in csv.DictReader(handle)] == ["'=Old", ""]
    assert [row["old_rel_path"] for row in _read_jsonl(jsonl_out)] == ["=Old", None]


# --- a result of procmon ---


@pytest.mark.os_agnostic
@pytest.mark.parametrize("fmt", ["csv", "jsonl"])
def test_a_result_is_exported_whole_with_its_columns_in_order(cli_runner: CliRunner, tmp_path: Path, fmt: str) -> None:
    source, output = write_result(tmp_path / "r.sdproc"), tmp_path / f"out.{fmt}"

    result = _export(cli_runner, str(source), "--format", fmt, "-o", str(output), "--json")

    assert result.exit_code == 0, result.output
    data = json.loads(result.stdout)["data"]
    # Seven changes, one of them with two causes; the hidden three are among them.
    assert (data["kind"], data["rows"]) == ("procmon", 8)
    rows = _read_csv(output) if fmt == "csv" else _read_jsonl(output)
    assert [tuple(row) for row in rows] == [PROCMON_COLUMNS] * 8
    stored = _view_rows(source)
    if fmt == "csv":
        assert rows == [{column: _csv_text(value) for column, value in row.items()} for row in stored]
    else:
        assert rows == stored
    without_cause = [row for row in rows if not row["process"]]
    assert [(row["explained"], row["events"] or None) for row in without_cause] == [("no", None)] * 3


@pytest.mark.os_agnostic
@pytest.mark.parametrize("prefix", ["=", "+", "-", "@", "\t", "\r"], ids=["eq", "plus", "minus", "at", "tab", "cr"])
def test_csv_neutralises_every_text_of_a_result(cli_runner: CliRunner, tmp_path: Path, prefix: str) -> None:
    """Whoever ran a program chose its command line, and the administrator opens the export."""
    bad = prefix + "cmd"
    program = LogProcess(name=bad, pid=-7, image_path=bad, user=bad, command_line=bad)
    done = dataclasses.replace(written_by(1, first_time=bad, last_time=bad, via=bad), operation=bad)
    change = Change(number=1, path=bad, value_name=bad, acts=[done])
    source = write_result(tmp_path / "r.sdproc", [change], {1: program})

    for fmt in ("csv", "jsonl"):
        result = _export(cli_runner, str(source), "--format", fmt, "-o", str(tmp_path / f"out.{fmt}"))
        assert result.exit_code == 0, result.output

    (cells,) = _read_csv(tmp_path / "out.csv")
    (kept,) = _read_jsonl(tmp_path / "out.jsonl")
    texts = {"path", "value_name", "process", "image_path", "user", "command_line", "operation"}
    texts |= {"first_time", "last_time", "via"}
    assert {column for column, cell in cells.items() if cell == "'" + bad} == texts
    assert {column for column, cell in kept.items() if cell == bad} == texts
    assert cells["pid"] == "-7"


@pytest.mark.os_agnostic
def test_a_damaged_result_is_not_exported(cli_runner: CliRunner, tmp_path: Path) -> None:
    source, output = write_result(tmp_path / "r.sdproc"), tmp_path / "out.csv"
    damage(source, "UPDATE causes SET via = x'01' WHERE change_id = 6")

    result = _export(cli_runner, str(source), "--format", "csv", "-o", str(output))

    assert result.exit_code == 1, result.output
    assert "invalid change row: via is not text" in result.stderr
    assert not output.exists()
    assert list(output.parent.glob(output.name + ".*" + PARTIAL_SUFFIX)) == []


@pytest.mark.os_agnostic
def test_an_export_leaves_the_warnings_of_a_result_to_show(cli_runner: CliRunner, tmp_path: Path) -> None:
    warning = Notice(code=NoticeCode.LOG_OTHER_HOST, message="the log is of another computer")
    source, output = write_result(tmp_path / "r.sdproc", notices=(warning,)), tmp_path / "out.csv"

    human = _export(cli_runner, str(source), "--format", "csv", "-o", str(output))
    as_json = _export(cli_runner, str(source), "--format", "csv", "-o", str(output), "--force", "--json")

    assert (human.stdout, human.stderr) == (f"Exported 8 rows to {output}\n", "")
    assert json.loads(as_json.stdout)["warnings"] == []


@pytest.mark.os_agnostic
def test_the_help_of_export_names_the_result(cli_runner: CliRunner) -> None:
    assert "a result of procmon" in flat(_export(cli_runner, "--help").output)
