"""The ``show`` command, driven through the real CLI on stores the production writers built."""

from __future__ import annotations

import dataclasses
import json
import sqlite3
from typing import TYPE_CHECKING, Any

import pytest
import rich_click as click
from cli_text import flat, squeezed
from click.testing import CliRunner
from lib_layered_config import Config, ConfigError
from snapshot_factory import root_info, write_snapshot

from sysdelta.adapters import cli as cli_mod
from sysdelta.adapters.cli.envelope import emit_rows
from sysdelta.adapters.store.diff import diff_snapshots
from sysdelta.application.models import DIFF_COLUMNS, SNAPSHOT_COLUMNS, DiffRequest
from sysdelta.composition import build_testing
from sysdelta.domain.enums import EntryKind
from sysdelta.domain.errors import StoreAccessError
from sysdelta.domain.records import FileRecord

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping, Sequence
    from pathlib import Path

    from click.testing import Result

    from sysdelta.composition import AppServices

ROOT = "/opt/data"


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
    return _snapshot(tmp_path / "s.sdsnap", [_dir("."), _file("a.txt"), _file("sub/b.txt")])


@pytest.fixture
def diff(tmp_path: Path) -> Path:
    """``added.txt`` and ``b.txt`` added, ``mod.txt`` modified (size, mtime), ``noisy.txt`` noise only."""
    old = _snapshot(tmp_path / "old.sdsnap", [_dir("."), _file("mod.txt"), _file("noisy.txt")])
    new = _snapshot(
        tmp_path / "new.sdsnap",
        [
            _dir("."),
            _file("mod.txt", size=2, mtime_ns=20),
            _file("noisy.txt", atime_ns=99),
            _file("added.txt"),
            _file("b.txt"),
        ],
    )
    output = tmp_path / "out.sddiff"
    diff_snapshots(DiffRequest(old=old, new=new, output=output, tool_version="0.0.0"))
    return output


def _show(runner: CliRunner, *args: str, obj: Any = build_testing) -> Result:
    return runner.invoke(cli_mod.cli, ["show", *args], obj=obj)


def _envelope(result: Result) -> dict[str, Any]:
    data: dict[str, Any] = json.loads(result.stdout)
    return data


@pytest.mark.os_agnostic
def test_show_lists_a_snapshot(cli_runner: CliRunner, snapshot: Path) -> None:
    result = _show(cli_runner, str(snapshot))

    assert result.exit_code == 0, result.output
    assert result.stdout.splitlines() == [
        f"dir {ROOT}",
        f"file {ROOT}/a.txt",
        f"file {ROOT}/sub/b.txt",
        "3 of 3 rows",
    ]


@pytest.mark.os_agnostic
def test_show_lists_a_diff_with_changed_fields(cli_runner: CliRunner, diff: Path) -> None:
    result = _show(cli_runner, str(diff))

    assert result.exit_code == 0, result.output
    assert result.stdout.splitlines() == [
        f"added {ROOT}/added.txt",
        f"added {ROOT}/b.txt",
        f"modified {ROOT}/mod.txt [mtime_ns,size]",
        "3 of 3 rows",
    ]


@pytest.mark.os_agnostic
def test_include_shows_a_hidden_row(cli_runner: CliRunner, diff: Path) -> None:
    result = _show(cli_runner, str(diff), "--include", "noise", "--category", "metadata")

    assert result.exit_code == 0, result.output
    assert result.stdout.splitlines() == [f"metadata {ROOT}/noisy.txt [atime_ns]", "1 of 1 rows"]


def _renamed(directory: Path) -> Path:
    """A diff in which ``=Old.txt`` became ``=old.txt`` and a file below a renamed folder grew."""
    info = root_info("data", ROOT, case_insensitive=True)
    old = write_snapshot(directory / "a.sdsnap", {info: [_file("=Old.txt"), _file("D\x1b/x")]})
    new = write_snapshot(directory / "b.sdsnap", {info: [_file("=old.txt"), _file("d\x1b/x", size=2)]})
    output = directory / "renamed.sddiff"
    diff_snapshots(DiffRequest(old=old, new=new, output=output, tool_version="0.0.0"))
    return output


@pytest.mark.os_agnostic
def test_a_renamed_entry_is_listed_with_its_old_path(cli_runner: CliRunner, tmp_path: Path) -> None:
    diff = _renamed(tmp_path)

    human = _show(cli_runner, str(diff))
    as_json = _show(cli_runner, str(diff), "--json")

    assert human.stdout.splitlines() == [
        f"metadata {ROOT}/=old.txt [name] (was =Old.txt)",
        f"silent {ROOT}/d\\x1b/x [size] (was D\\x1b/x)",
        "2 of 2 rows",
    ]
    assert [row["old_rel_path"] for row in _envelope(as_json)["data"]["rows"]] == ["=Old.txt", "D\x1b/x"]


@pytest.mark.os_agnostic
def test_limit_cuts_the_rows_but_not_the_total(cli_runner: CliRunner, snapshot: Path) -> None:
    human = _show(cli_runner, str(snapshot), "--limit", "2")
    as_json = _show(cli_runner, str(snapshot), "--limit", "2", "--json")

    data = _envelope(as_json)["data"]
    assert human.exit_code == 0, human.output
    assert human.stdout.splitlines()[-1] == "2 of 3 rows"
    assert len(human.stdout.splitlines()) == 3
    assert (data["shown"], data["total"], len(data["rows"])) == (2, 3, 2)


@pytest.mark.os_agnostic
@pytest.mark.parametrize(("fixture", "columns"), [("snapshot", SNAPSHOT_COLUMNS), ("diff", DIFF_COLUMNS)])
def test_json_rows_parse_and_match_the_file(
    cli_runner: CliRunner, request: pytest.FixtureRequest, fixture: str, columns: tuple[str, ...]
) -> None:
    path: Path = request.getfixturevalue(fixture)

    result = _show(cli_runner, str(path), "--json")

    envelope = _envelope(result)
    assert result.exit_code == 0, result.output
    assert (envelope["ok"], envelope["command"], envelope["warnings"]) == (True, "show", [])
    assert list(envelope["data"]) == ["kind", "total", "shown", "rows"]
    assert envelope["data"]["kind"] == fixture
    assert envelope["data"]["total"] == envelope["data"]["shown"] == len(envelope["data"]["rows"]) == 3
    assert all(list(row) == list(columns) for row in envelope["data"]["rows"])


@pytest.mark.os_agnostic
def test_json_diff_row_values_are_as_stored(cli_runner: CliRunner, diff: Path) -> None:
    result = _show(cli_runner, str(diff), "--json", "--path", "*/mod.txt")

    (row,) = _envelope(result)["data"]["rows"]
    assert (row["category"], row["changed"], row["noise"], row["volatile"]) == ("modified", ["mtime_ns", "size"], 0, 0)
    assert (row["old_size"], row["new_size"]) == (1, 2)


@pytest.mark.os_agnostic
@pytest.mark.parametrize("option", [["--category", "added"], ["--include", "noise"]], ids=["category", "include"])
def test_a_diff_only_option_on_a_snapshot_is_a_usage_error(
    cli_runner: CliRunner, snapshot: Path, option: list[str]
) -> None:
    result = _show(cli_runner, str(snapshot), *option)

    assert result.exit_code == 2, result.output
    assert option[0] in result.stderr
    assert "diff only" in flat(result.stderr)
    assert result.stdout == ""


@pytest.mark.os_agnostic
def test_category_on_a_snapshot_is_a_usage_error(cli_runner: CliRunner, snapshot: Path) -> None:
    result = _show(cli_runner, str(snapshot), "--category", "added", "--json")

    assert result.exit_code == 2, result.output
    assert "--category" in result.stderr
    assert result.stdout == ""


@pytest.mark.os_agnostic
def test_include_on_a_snapshot_is_a_usage_error(cli_runner: CliRunner, snapshot: Path) -> None:
    result = _show(cli_runner, str(snapshot), "--include", "all")

    assert result.exit_code == 2, result.output
    assert "--include" in result.stderr


@pytest.mark.os_agnostic
def test_an_unknown_category_is_a_usage_error(cli_runner: CliRunner, diff: Path) -> None:
    result = _show(cli_runner, str(diff), "--category", "renamed")

    assert result.exit_code == 2, result.output
    assert "renamed" in result.stderr


@pytest.mark.os_agnostic
def test_limit_zero_is_a_usage_error(cli_runner: CliRunner, diff: Path) -> None:
    result = _show(cli_runner, str(diff), "--limit", "0")

    assert result.exit_code == 2, result.output
    assert "--limit" in result.stderr


@pytest.mark.os_agnostic
def test_a_control_character_in_a_name_is_escaped_in_human_output(cli_runner: CliRunner, tmp_path: Path) -> None:
    name = "a\x1b[31m"
    path = _snapshot(tmp_path / "s.sdsnap", [_file(name)])

    human = _show(cli_runner, str(path))
    as_json = _show(cli_runner, str(path), "--json")

    assert human.exit_code == 0, human.output
    assert "\\x1b" in human.stdout
    assert "\x1b" not in human.stdout
    assert _envelope(as_json)["data"]["rows"][0]["rel_path"] == name


@pytest.mark.os_agnostic
@pytest.mark.parametrize("as_json", [False, True], ids=["human", "json"])
def test_a_non_store_file_exits_1(cli_runner: CliRunner, tmp_path: Path, as_json: bool) -> None:
    path = tmp_path / "notes.sdsnap"
    path.write_text("plain text, not a database\n" * 40, encoding="utf-8")

    result = _show(cli_runner, str(path), *(["--json"] if as_json else []))

    assert result.exit_code == 1, result.output
    if as_json:
        envelope = _envelope(result)
        assert (envelope["ok"], envelope["error"]["type"]) == (False, "StoreFormatError")
    else:
        assert result.stderr.startswith("Error: ")
        assert "not a sysdelta store" in result.stderr


@pytest.mark.os_agnostic
def test_a_missing_file_is_a_usage_error(cli_runner: CliRunner, tmp_path: Path) -> None:
    result = _show(cli_runner, str(tmp_path / "missing.sdsnap"), "--json")

    assert result.exit_code == 2, result.output
    assert "missing.sdsnap" in squeezed(result.stderr)
    assert result.stdout == ""


@pytest.mark.os_agnostic
def test_a_directory_argument_is_a_usage_error(cli_runner: CliRunner, tmp_path: Path) -> None:
    result = _show(cli_runner, str(tmp_path))

    assert result.exit_code == 2, result.output
    assert "directory" in result.stderr


@pytest.mark.os_agnostic
def test_show_runs_when_the_configuration_cannot_be_loaded(cli_runner: CliRunner, snapshot: Path) -> None:
    def get_config(**_kwargs: Any) -> Config:
        raise ConfigError("Invalid TOML in /etc/xdg/app/config.toml")

    def factory() -> AppServices:
        return dataclasses.replace(build_testing(), get_config=get_config)

    result = _show(cli_runner, str(snapshot), obj=factory)

    assert result.exit_code == 0, result.output
    assert result.stdout.splitlines()[-1] == "3 of 3 rows"


@pytest.mark.os_agnostic
def test_json_output_with_no_rows_is_still_one_document(cli_runner: CliRunner, diff: Path) -> None:
    result = _show(cli_runner, str(diff), "--json", "--path", "*/nothing-matches")

    assert result.exit_code == 0, result.output
    assert _envelope(result)["data"] == {"kind": "diff", "total": 0, "shown": 0, "rows": []}


@pytest.mark.os_agnostic
def test_emit_rows_writes_one_json_document() -> None:
    @click.command()
    def demo() -> None:
        emit_rows("demo", {"kind": "diff", "total": 2}, iter([{"a": 1}, {"a": [chr(0xE9)]}]), [])

    result = CliRunner().invoke(demo)

    assert result.exit_code == 0, result.output
    assert result.stdout.endswith("}\n")
    assert json.loads(result.stdout) == {
        "ok": True,
        "command": "demo",
        "data": {"kind": "diff", "total": 2, "rows": [{"a": 1}, {"a": [chr(0xE9)]}]},
        "warnings": [],
    }


@pytest.mark.os_agnostic
def test_emit_rows_passes_a_failure_from_the_row_source_on() -> None:
    def failing() -> Iterator[Mapping[str, object]]:
        yield {"a": 1}
        raise StoreAccessError("/opt/x.sddiff: cannot access the store: disk I/O error")

    @click.command()
    def demo() -> None:
        emit_rows("demo", {"total": 2}, failing(), [])

    result = CliRunner().invoke(demo)

    assert isinstance(result.exception, StoreAccessError)
    assert result.stdout.startswith('{"ok": true, "command": "demo", "data": {"total": 2, "rows": [{"a": 1}')


@pytest.mark.os_agnostic
@pytest.mark.parametrize("as_json", [False, True], ids=["human", "json"])
def test_a_corrupt_row_exits_1(cli_runner: CliRunner, diff: Path, as_json: bool) -> None:
    """The counting pass reads every row before anything is written, so the envelope still forms."""
    connection = sqlite3.connect(diff)
    connection.execute("UPDATE changes SET changed = 'not json' WHERE rel_path = 'mod.txt'")
    connection.commit()
    connection.close()

    result = _show(cli_runner, str(diff), *(["--json"] if as_json else []))

    assert result.exit_code == 1, result.output
    if as_json:
        envelope = _envelope(result)
        assert (envelope["ok"], envelope["error"]["type"]) == (False, "StoreFormatError")
        assert "changed is not JSON" in envelope["error"]["message"]
    else:
        assert result.stdout == ""
        assert result.stderr.startswith("Error: ")
        assert "changed is not JSON" in result.stderr


@pytest.mark.os_agnostic
@pytest.mark.parametrize("as_json", [False, True], ids=["human", "json"])
def test_a_change_row_of_a_missing_root_is_refused(cli_runner: CliRunner, diff: Path, as_json: bool) -> None:
    """Rows whose root has no ``roots`` row are refused, never dropped from the listing and its total."""
    connection = sqlite3.connect(diff)
    connection.execute("DELETE FROM roots WHERE label = 'data'")
    connection.commit()
    connection.close()

    result = _show(cli_runner, str(diff), *(["--json"] if as_json else []))

    assert result.exit_code == 1, result.output
    if as_json:
        envelope = _envelope(result)
        assert (envelope["ok"], envelope["error"]["type"]) == (False, "StoreFormatError")
        assert "root 'data' has no roots row" in envelope["error"]["message"]
    else:
        assert result.stdout == ""
        assert "root 'data' has no roots row" in result.stderr
