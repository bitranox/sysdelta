"""The ``diff`` command, driven through the real CLI on snapshots the real ``snap`` command took."""

from __future__ import annotations

import dataclasses
import json
import os
import shutil
import sqlite3
import stat
import sys
from typing import TYPE_CHECKING, Any

import pytest
from cli_text import flat, squeezed
from fs_walk_helpers import YEAR_2300_NS, YEAR_2400_NS, set_far_future_mtime_ns
from lib_layered_config import Config

from sysdelta.adapters import cli as cli_mod
from sysdelta.adapters.cli.main import main
from sysdelta.adapters.fs.roots import absolute_path
from sysdelta.composition import build_production, build_testing
from sysdelta.domain.enums import DiffCategory

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from click.testing import CliRunner, Result

    from sysdelta.composition import AppServices

CATEGORY_VALUES = [category.value for category in DiffCategory]


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    root = tmp_path / "tree"
    (root / "sub").mkdir(parents=True)
    (root / "keep.txt").write_text("control\n", encoding="utf-8")
    (root / "gone.txt").write_text("to be deleted\n", encoding="utf-8")
    (root / "grow.txt").write_text("short\n", encoding="utf-8")
    (root / "same.txt").write_text("aaaa\n", encoding="utf-8")
    (root / "sub" / "b.txt").write_text("beta\n", encoding="utf-8")
    return root


def _snap(runner: CliRunner, output: Path, *args: str) -> None:
    result = runner.invoke(cli_mod.cli, ["snap", "-o", str(output), *args], obj=build_testing)
    assert result.exit_code == 0, result.output


def _diff(runner: CliRunner, *args: str) -> Result:
    return runner.invoke(cli_mod.cli, ["diff", *args], obj=build_testing)


def _envelope(result: Result) -> dict[str, Any]:
    data: dict[str, Any] = json.loads(result.stdout)
    return data


def _rows(path: Path, sql: str = "SELECT * FROM changes ORDER BY change_id") -> list[sqlite3.Row]:
    connection = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    try:
        return list(connection.execute(sql))
    finally:
        connection.close()


def _by_rel_path(path: Path) -> dict[str, sqlite3.Row]:
    return {row["rel_path"]: row for row in _rows(path)}


def _is_absent_or_atime_only(row: sqlite3.Row | None) -> bool:
    """True when an entry has no row, or only an access-time row (the first snap's read sets atime
    where O_NOATIME is not available)."""
    if row is None:
        return True
    return row["category"] == "metadata" and json.loads(row["changed"]) == ["atime_ns"]


def _bump_mtime(path: Path, before: os.stat_result) -> None:
    """Move *path*'s mtime one second past *before*, so a coarse clock cannot hide the rewrite."""
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns + 1_000_000_000))


def _before_and_after(runner: CliRunner, tree: Path, tmp_path: Path, *snap_args: str) -> tuple[Path, Path]:
    before = tmp_path / "before.sdsnap"
    _snap(runner, before, "--path", f"t={tree}", *snap_args)
    return before, tmp_path / "after.sdsnap"


@pytest.mark.os_agnostic
def test_diff_reports_added_deleted_modified_and_silent(cli_runner: CliRunner, tree: Path, tmp_path: Path) -> None:
    before, after = _before_and_after(cli_runner, tree, tmp_path)
    (tree / "new.txt").write_text("fresh\n", encoding="utf-8")
    (tree / "gone.txt").unlink()
    grow_stat = (tree / "grow.txt").stat()
    (tree / "grow.txt").write_text("a much longer content\n", encoding="utf-8")
    _bump_mtime(tree / "grow.txt", grow_stat)
    same_stat = (tree / "same.txt").stat()
    (tree / "same.txt").write_text("bbbb\n", encoding="utf-8")
    os.utime(tree / "same.txt", ns=(same_stat.st_atime_ns, same_stat.st_mtime_ns))
    _snap(cli_runner, after, "--path", f"t={tree}")
    output = tmp_path / "out.sddiff"

    result = _diff(cli_runner, str(before), str(after), "-o", str(output), "--json")
    rows = _by_rel_path(output)

    assert result.exit_code == 0, result.output
    assert _envelope(result)["ok"] is True
    assert {name: rows[name]["category"] for name in ("new.txt", "gone.txt", "grow.txt", "same.txt")} == {
        "new.txt": "added",
        "gone.txt": "deleted",
        "grow.txt": "modified",
        "same.txt": "silent",
    }
    assert _is_absent_or_atime_only(rows.get("keep.txt"))


@pytest.mark.os_agnostic
def test_a_touched_file_is_metadata(cli_runner: CliRunner, tree: Path, tmp_path: Path) -> None:
    before, after = _before_and_after(cli_runner, tree, tmp_path)
    _bump_mtime(tree / "keep.txt", (tree / "keep.txt").stat())
    _snap(cli_runner, after, "--path", f"t={tree}")
    output = tmp_path / "out.sddiff"

    result = _diff(cli_runner, str(before), str(after), "-o", str(output))
    row = _by_rel_path(output)["keep.txt"]

    assert result.exit_code == 0, result.output
    assert row["category"] == "metadata"
    assert "mtime_ns" in json.loads(row["changed"])


@pytest.mark.os_agnostic
def test_a_file_replaced_by_a_directory_is_type_changed(cli_runner: CliRunner, tree: Path, tmp_path: Path) -> None:
    before, after = _before_and_after(cli_runner, tree, tmp_path)
    (tree / "keep.txt").unlink()
    (tree / "keep.txt").mkdir()
    _snap(cli_runner, after, "--path", f"t={tree}")
    output = tmp_path / "out.sddiff"

    result = _diff(cli_runner, str(before), str(after), "-o", str(output))
    row = _by_rel_path(output)["keep.txt"]

    assert result.exit_code == 0, result.output
    assert (row["category"], row["old_kind"], row["new_kind"]) == ("type_changed", "file", "dir")


def _changed_tree_diff(runner: CliRunner, tree: Path, tmp_path: Path, *diff_args: str) -> tuple[Result, Path]:
    before, after = _before_and_after(runner, tree, tmp_path)
    (tree / "new.txt").write_text("fresh\n", encoding="utf-8")
    (tree / "gone.txt").unlink()
    _snap(runner, after, "--path", f"t={tree}")
    output = tmp_path / "out.sddiff"
    return _diff(runner, str(before), str(after), "-o", str(output), *diff_args), output


@pytest.mark.os_agnostic
def test_the_summary_counts_match_the_file(cli_runner: CliRunner, tree: Path, tmp_path: Path) -> None:
    result, output = _changed_tree_diff(cli_runner, tree, tmp_path, "--json")
    data = _envelope(result)["data"]
    visible = _rows(
        output,
        "SELECT category, COUNT(*) AS n FROM changes WHERE noise = 0 AND volatile = 0 AND category != 'self' "
        "GROUP BY category",
    )
    (total,) = _rows(output, "SELECT COUNT(*) AS n FROM changes")

    assert result.exit_code == 0, result.output
    assert data["summary"] == dict.fromkeys(CATEGORY_VALUES, 0) | {row["category"]: row["n"] for row in visible}
    assert data["changes"] == total["n"]
    assert data["output"] == absolute_path(str(output))
    assert data["roots"] == [{"label": "t", "paired": True, "not_comparable": []}]
    assert set(data["hidden"]) == {"self", "noise", "volatile"}


@pytest.mark.os_agnostic
def test_the_first_snapshot_inside_the_tree_is_hidden_as_self(
    cli_runner: CliRunner, tree: Path, tmp_path: Path
) -> None:
    before = tree / "before.sdsnap"
    _snap(cli_runner, before, "--path", f"t={tree}")
    after = tmp_path / "after.sdsnap"
    _snap(cli_runner, after, "--path", f"t={tree}")
    output = tmp_path / "out.sddiff"

    hidden = _diff(cli_runner, str(before), str(after), "-o", str(output), "--json")
    shown = _diff(cli_runner, str(before), str(after), "-o", str(output), "--force", "--json", "--include", "self")
    hidden_data, shown_data = _envelope(hidden)["data"], _envelope(shown)["data"]

    assert (hidden.exit_code, shown.exit_code) == (0, 0), hidden.output + shown.output
    assert _by_rel_path(output)["before.sdsnap"]["category"] == "self"
    assert hidden_data["summary"]["added"] == 0
    assert hidden_data["hidden"]["self"] >= 1
    assert shown_data["summary"]["self"] >= 1


@pytest.mark.os_posix
def test_a_first_snapshot_spelled_through_a_symlink_into_the_tree_is_hidden_as_self(
    cli_runner: CliRunner, tree: Path, tmp_path: Path
) -> None:
    # Creating a symlink on Windows needs a privilege a test cannot assume.
    link = tmp_path / "link"
    link.symlink_to(tree, target_is_directory=True)
    before = link / "before.sdsnap"
    _snap(cli_runner, before, "--path", f"t={tree}")
    after = tmp_path / "after.sdsnap"
    _snap(cli_runner, after, "--path", f"t={tree}")
    output = tmp_path / "out.sddiff"

    result = _diff(cli_runner, str(before), str(after), "-o", str(output), "--json")

    assert result.exit_code == 0, result.output
    assert _by_rel_path(output)["before.sdsnap"]["category"] == "self"
    assert _envelope(result)["data"]["summary"]["added"] == 0


@pytest.mark.os_agnostic
def test_a_leftover_partial_of_the_first_snapshot_is_hidden_as_self(
    cli_runner: CliRunner, tree: Path, tmp_path: Path
) -> None:
    before = tree / "before.sdsnap"
    _snap(cli_runner, before, "--path", f"t={tree}")
    # A later run to the same output was killed and left its partial file in the tree.
    leftover = tree / "before.sdsnap.0123456789abcdef.partial"
    leftover.write_bytes(b"half a store")
    after = tmp_path / "after.sdsnap"
    _snap(cli_runner, after, "--path", f"t={tree}")
    output = tmp_path / "out.sddiff"

    result = _diff(cli_runner, str(before), str(after), "-o", str(output), "--json")

    assert result.exit_code == 0, result.output
    assert _by_rel_path(output)[leftover.name]["category"] == "self"
    assert _envelope(result)["data"]["summary"]["added"] == 0


@pytest.mark.os_agnostic
def test_a_planted_partial_file_is_recorded_and_self_while_a_partial_named_directory_is_added(
    cli_runner: CliRunner, tree: Path, tmp_path: Path
) -> None:
    before = tree / "before.sdsnap"
    _snap(cli_runner, before, "--path", f"t={tree}")
    planted = tree / "before.sdsnap.0123456789abcdef.partial"
    planted.write_bytes(b"not a store")
    directory = tree / "before.sdsnap.fedcba9876543210.partial"
    directory.mkdir()
    (directory / "inner.txt").write_bytes(b"inner\n")
    after = tmp_path / "after.sdsnap"
    _snap(cli_runner, after, "--path", f"t={tree}")
    output = tmp_path / "out.sddiff"

    result = _diff(cli_runner, str(before), str(after), "-o", str(output), "--json")
    rows = _by_rel_path(output)
    shown = cli_runner.invoke(cli_mod.cli, ["show", str(output), "--json"], obj=build_testing)
    with_self = cli_runner.invoke(cli_mod.cli, ["show", str(output), "--json", "--include", "self"], obj=build_testing)

    assert result.exit_code == 0, result.output
    assert rows[planted.name]["category"] == "self"
    assert (rows[directory.name]["category"], rows[f"{directory.name}/inner.txt"]["category"]) == ("added", "added")
    assert _envelope(result)["data"]["summary"]["added"] == 2
    assert planted.name not in [row["rel_path"] for row in _envelope(shown)["data"]["rows"]]
    assert planted.name in [row["rel_path"] for row in _envelope(with_self)["data"]["rows"]]


@pytest.mark.os_posix
def test_a_fifo_named_like_a_partial_file_is_added_not_self(cli_runner: CliRunner, tree: Path, tmp_path: Path) -> None:
    """The tool writes a partial file as a regular file, so a FIFO with that name is someone else's."""
    if sys.platform == "win32":  # narrows os.mkfifo for the type checker; the marker skips it there
        pytest.skip("Windows has no os.mkfifo")
    before = tree / "before.sdsnap"
    _snap(cli_runner, before, "--path", f"t={tree}")
    fifo = tree / "before.sdsnap.0123456789abcdef.partial"
    os.mkfifo(fifo)
    after = tmp_path / "after.sdsnap"
    _snap(cli_runner, after, "--path", f"t={tree}")
    output = tmp_path / "out.sddiff"

    result = _diff(cli_runner, str(before), str(after), "-o", str(output), "--json")
    shown = cli_runner.invoke(cli_mod.cli, ["show", str(output), "--json"], obj=build_testing)

    assert result.exit_code == 0, result.output
    assert _by_rel_path(output)[fifo.name]["category"] == "added"
    assert fifo.name in [row["rel_path"] for row in _envelope(shown)["data"]["rows"]]


@pytest.mark.os_agnostic
def test_a_partial_named_directory_replaced_by_a_file_is_type_changed_not_self(
    cli_runner: CliRunner, tree: Path, tmp_path: Path
) -> None:
    """A row whose kind changed between the snapshots is no partial file of the tool."""
    before = tree / "before.sdsnap"
    replaced = tree / "before.sdsnap.fedcba9876543210.partial"
    replaced.mkdir()
    _snap(cli_runner, before, "--path", f"t={tree}")
    replaced.rmdir()
    replaced.write_bytes(b"now a file\n")
    after = tmp_path / "after.sdsnap"
    _snap(cli_runner, after, "--path", f"t={tree}")
    output = tmp_path / "out.sddiff"

    result = _diff(cli_runner, str(before), str(after), "-o", str(output), "--json")
    shown = cli_runner.invoke(cli_mod.cli, ["show", str(output), "--json"], obj=build_testing)

    assert result.exit_code == 0, result.output
    assert _by_rel_path(output)[replaced.name]["category"] == "type_changed"
    assert replaced.name in [row["rel_path"] for row in _envelope(shown)["data"]["rows"]]


@pytest.mark.os_agnostic
def test_include_all_shows_every_group(cli_runner: CliRunner, tree: Path, tmp_path: Path) -> None:
    before = tree / "before.sdsnap"
    _snap(cli_runner, before, "--path", f"t={tree}")
    cache = tree / "sub" / ".cache"
    cache.mkdir()
    (cache / "x").write_text("cached\n", encoding="utf-8")
    after = tmp_path / "after.sdsnap"
    _snap(cli_runner, after, "--path", f"t={tree}")
    output = tmp_path / "out.sddiff"

    result = _diff(cli_runner, str(before), str(after), "-o", str(output), "--json", "--include", "all")
    data = _envelope(result)["data"]

    assert result.exit_code == 0, result.output
    assert sum(data["summary"].values()) == data["changes"]
    assert data["hidden"]["self"] >= 1
    assert data["hidden"]["volatile"] >= 1


@pytest.mark.os_agnostic
def test_the_written_file_does_not_depend_on_include(cli_runner: CliRunner, tree: Path, tmp_path: Path) -> None:
    result, output = _changed_tree_diff(cli_runner, tree, tmp_path)
    other = tmp_path / "other.sddiff"
    before, after = tmp_path / "before.sdsnap", tmp_path / "after.sdsnap"

    again = _diff(cli_runner, str(before), str(after), "-o", str(other), "--include", "all")

    assert (result.exit_code, again.exit_code) == (0, 0)
    query = "SELECT root, match_key, category, noise, volatile, changed FROM changes"
    assert _rows(output, query) == _rows(other, query)


@pytest.mark.os_agnostic
def test_human_output_lists_every_category(cli_runner: CliRunner, tree: Path, tmp_path: Path) -> None:
    result, output = _changed_tree_diff(cli_runner, tree, tmp_path)
    lines = result.stdout.splitlines()

    assert result.exit_code == 0, result.output
    assert lines[0] == f"Diff written: {absolute_path(str(output))}"
    for value in CATEGORY_VALUES:
        matching = [line.split() for line in lines if line.split()[:1] == [value]]
        assert len(matching) == 1, value
        assert matching[0][1].isdigit()
        assert len(matching[0]) == 2
    assert sum(1 for line in lines if line.startswith("hidden: ")) == 1


@pytest.mark.os_agnostic
def test_human_summary_lines_have_the_pinned_format(cli_runner: CliRunner, tree: Path, tmp_path: Path) -> None:
    human, _output = _changed_tree_diff(cli_runner, tree, tmp_path)
    json_result = _diff(
        cli_runner,
        str(tmp_path / "before.sdsnap"),
        str(tmp_path / "after.sdsnap"),
        "-o",
        str(tmp_path / "other.sddiff"),
        "--json",
    )
    data = _envelope(json_result)["data"]
    added = data["summary"]["added"]
    hidden = data["hidden"]

    assert added >= 1
    assert f"{'added':<13}{added}" in human.stdout.splitlines()
    assert f"hidden: self {hidden['self']}, noise {hidden['noise']}, volatile {hidden['volatile']}" in (
        human.stdout.splitlines()
    )


@pytest.mark.os_linux
def test_ignore_case_snapshots_pair_renamed_paths(cli_runner: CliRunner, tmp_path: Path) -> None:
    def run(name: str, *flags: str) -> dict[str, str]:
        base = tmp_path / name
        root = base / "tree"
        (root / "Dir").mkdir(parents=True)
        (root / "Dir" / "File.txt").write_text("x\n", encoding="utf-8")
        _snap(cli_runner, base / "a.sdsnap", "--path", f"t={root}", *flags)
        (root / "Dir").rename(root / "dir")
        (root / "dir" / "File.txt").rename(root / "dir" / "file.txt")
        _snap(cli_runner, base / "b.sdsnap", "--path", f"t={root}", *flags)
        output = base / "out.sddiff"
        result = _diff(cli_runner, str(base / "a.sdsnap"), str(base / "b.sdsnap"), "-o", str(output))
        assert result.exit_code == 0, result.output
        return {row["rel_path"]: row["category"] for row in _rows(output) if row["category"] in {"added", "deleted"}}

    assert run("folded", "--ignore-case") == {}
    assert run("exact", "--no-ignore-case") == {
        "Dir": "deleted",
        "Dir/File.txt": "deleted",
        "dir": "added",
        "dir/file.txt": "added",
    }


@pytest.mark.os_agnostic
def test_an_input_that_is_a_directory_is_a_usage_error(cli_runner: CliRunner, tree: Path, tmp_path: Path) -> None:
    before, _after = _before_and_after(cli_runner, tree, tmp_path)
    output = tmp_path / "out.sddiff"

    result = _diff(cli_runner, str(before), str(tree), "-o", str(output))

    assert result.exit_code == 2, result.output
    assert "is not a file" in flat(result.stderr)
    assert result.stdout == ""
    assert not output.exists()


@pytest.mark.os_agnostic
def test_an_empty_output_is_a_usage_error_naming_the_option(
    cli_runner: CliRunner, tree: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # os.path.abspath("") is the working directory, so an empty -o was refused only later, as
    # "the output path is a directory" with exit 1.
    before, _after = _before_and_after(cli_runner, tree, tmp_path)
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    monkeypatch.chdir(cwd)

    result = _diff(cli_runner, str(before), str(before), "-o", "")

    assert result.exit_code == 2, result.output
    assert '-o/--output "": the path is empty' in flat(result.stderr)
    assert result.stdout == ""
    assert list(cwd.iterdir()) == []


@pytest.mark.os_agnostic
def test_a_missing_input_is_a_usage_error(cli_runner: CliRunner, tree: Path, tmp_path: Path) -> None:
    before, _after = _before_and_after(cli_runner, tree, tmp_path)
    output = tmp_path / "out.sddiff"

    result = _diff(cli_runner, str(tmp_path / "missing.sdsnap"), str(before), "-o", str(output), "--json")

    assert result.exit_code == 2, result.output
    assert "missing.sdsnap" in squeezed(result.stderr)
    assert result.stdout == ""
    assert not output.exists()


@pytest.mark.os_agnostic
def test_a_non_snapshot_input_exits_1(cli_runner: CliRunner, tree: Path, tmp_path: Path) -> None:
    before, _after = _before_and_after(cli_runner, tree, tmp_path)
    bogus = tmp_path / "bogus.sdsnap"
    bogus.write_text("plain text, not a store\n" * 100, encoding="utf-8")
    output = tmp_path / "out.sddiff"

    result = _diff(cli_runner, str(bogus), str(before), "-o", str(output), "--json")
    envelope = _envelope(result)

    assert result.exit_code == 1, result.output
    assert (envelope["ok"], envelope["command"], envelope["error"]["type"]) == (False, "diff", "StoreFormatError")
    assert not output.exists()


@pytest.mark.os_agnostic
def test_an_existing_output_exits_1(cli_runner: CliRunner, tree: Path, tmp_path: Path) -> None:
    before, _after = _before_and_after(cli_runner, tree, tmp_path)
    output = tmp_path / "out.sddiff"
    output.write_text("keep me", encoding="utf-8")

    result = _diff(cli_runner, str(before), str(before), "-o", str(output))

    assert result.exit_code == 1, result.output
    assert result.stderr.startswith("Error: ")
    assert "--force" in result.stderr
    assert output.read_text(encoding="utf-8") == "keep me"


@pytest.mark.os_agnostic
def test_an_output_that_is_a_directory_exits_1_even_with_force(
    cli_runner: CliRunner, tree: Path, tmp_path: Path
) -> None:
    before, _after = _before_and_after(cli_runner, tree, tmp_path)
    output = tmp_path / "out.sddiff"
    output.mkdir()

    result = _diff(cli_runner, str(before), str(before), "-o", str(output), "--force", "--json")

    assert result.exit_code == 1, result.output
    assert _envelope(result)["error"]["type"] == "StoreAccessError"
    assert output.is_dir()


@pytest.mark.os_posix
def test_the_diff_file_is_private(cli_runner: CliRunner, tree: Path, tmp_path: Path) -> None:
    result, output = _changed_tree_diff(cli_runner, tree, tmp_path)

    assert result.exit_code == 0, result.output
    assert stat.S_IMODE(output.stat().st_mode) == 0o600


def _three_root_snapshots(runner: CliRunner, tmp_path: Path) -> tuple[Path, Path]:
    dirs = {name: tmp_path / name for name in ("zz", "aa", "mm")}
    for directory in dirs.values():
        directory.mkdir()
    old, new = tmp_path / "old.sdsnap", tmp_path / "new.sdsnap"
    _snap(runner, old, "--path", f"zz={dirs['zz']}", "--path", f"aa={dirs['aa']}")
    _snap(runner, new, "--path", f"mm={dirs['mm']}")
    return old, new


@pytest.mark.os_agnostic
def test_unpaired_root_warnings_are_in_label_order(cli_runner: CliRunner, tmp_path: Path) -> None:
    old, new = _three_root_snapshots(cli_runner, tmp_path)

    result = _diff(cli_runner, str(old), str(new), "-o", str(tmp_path / "out.sddiff"))
    warnings = [line for line in result.stderr.splitlines() if line.startswith("Warning: ")]

    assert result.exit_code == 0, result.output
    assert warnings == [
        "Warning: root aa exists only in the old snapshot; all its entries are reported as deleted",
        "Warning: root mm exists only in the new snapshot; all its entries are reported as added",
        "Warning: root zz exists only in the old snapshot; all its entries are reported as deleted",
    ]


@pytest.mark.os_agnostic
def test_unpaired_roots_warn(cli_runner: CliRunner, tmp_path: Path) -> None:
    old, new = _three_root_snapshots(cli_runner, tmp_path)

    result = _diff(cli_runner, str(old), str(new), "-o", str(tmp_path / "out.sddiff"), "--json")
    envelope = _envelope(result)

    assert result.exit_code == 0, result.output
    assert [warning["code"] for warning in envelope["warnings"]] == ["unpaired_root"] * 3
    assert envelope["data"]["roots"] == [
        {"label": "aa", "paired": False, "not_comparable": []},
        {"label": "mm", "paired": False, "not_comparable": []},
        {"label": "zz", "paired": False, "not_comparable": []},
    ]
    assert result.stderr == ""


@pytest.mark.os_agnostic
def test_a_root_mismatch_exits_1_naming_the_options(cli_runner: CliRunner, tree: Path, tmp_path: Path) -> None:
    old, new = tmp_path / "old.sdsnap", tmp_path / "new.sdsnap"
    _snap(cli_runner, old, "--path", f"t={tree}", "--ignore-case")
    _snap(cli_runner, new, "--path", f"t={tree}", "--no-ignore-case")

    result = _diff(cli_runner, str(old), str(new), "-o", str(tmp_path / "out.sddiff"), "--json")
    error = _envelope(result)["error"]

    assert result.exit_code == 1, result.output
    assert error["type"] == "RootMismatchError"
    assert "--ignore-case" in error["message"]
    assert "--no-ignore-case" in error["message"]


@pytest.mark.os_agnostic
def test_an_unknown_include_group_is_a_usage_error(cli_runner: CliRunner, tree: Path, tmp_path: Path) -> None:
    before, _after = _before_and_after(cli_runner, tree, tmp_path)

    result = _diff(cli_runner, str(before), str(before), "-o", str(tmp_path / "out.sddiff"), "--include", "bogus")

    assert result.exit_code == 2, result.output
    assert "bogus" in result.stderr


@pytest.mark.os_agnostic
def test_a_relative_output_is_made_absolute(
    cli_runner: CliRunner, tree: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    before, _after = _before_and_after(cli_runner, tree, tmp_path)
    monkeypatch.chdir(tmp_path)

    result = _diff(cli_runner, "before.sdsnap", str(before), "-o", "rel.sddiff", "--json")

    assert result.exit_code == 0, result.output
    assert _envelope(result)["data"]["output"] == absolute_path(str(tmp_path / "rel.sddiff"))
    assert (tmp_path / "rel.sddiff").is_file()


def _with_config(config: Config) -> Callable[[], AppServices]:
    def get_config(**_kwargs: Any) -> Config:
        return config

    return lambda: dataclasses.replace(build_testing(), get_config=get_config)


@pytest.mark.os_agnostic
def test_diff_settings_from_the_configuration_reach_the_run(tree: Path, tmp_path: Path) -> None:
    before, after = tmp_path / "before.sdsnap", tmp_path / "after.sdsnap"
    snapped = main(["snap", "-o", str(before), "--path", str(tree)], services_factory=build_testing)
    (tree / "new.txt").write_text("fresh\n", encoding="utf-8")
    snapped_again = main(["snap", "-o", str(after), "--path", str(tree)], services_factory=build_testing)
    factory = _with_config(Config({"diff": {"batch_rows": 1}}, {}))

    code = main(["diff", str(before), str(after), "-o", str(tmp_path / "o.sddiff")], services_factory=factory)

    assert (snapped, snapped_again, code) == (0, 0, 0)
    assert _by_rel_path(tmp_path / "o.sddiff")["new.txt"]["category"] == "added"


@pytest.mark.os_agnostic
def test_an_invalid_diff_setting_exits_78_before_the_inputs_are_checked(cli_runner: CliRunner, tmp_path: Path) -> None:
    factory = _with_config(Config({"diff": {"batch_rows": 0}}, {}))
    output = tmp_path / "out.sddiff"

    result = cli_runner.invoke(
        cli_mod.cli, ["diff", str(tmp_path / "missing-a"), str(tmp_path / "missing-b"), "-o", str(output)], obj=factory
    )

    assert result.exit_code == 78, result.output
    assert result.stderr.startswith("Error: diff.batch_rows: ")
    assert list(tmp_path.iterdir()) == []


@pytest.mark.os_agnostic
def test_production_wiring_has_the_diff_service() -> None:
    assert callable(build_production().diff_snapshots)
    assert callable(build_testing().diff_snapshots)


@pytest.mark.os_agnostic
def test_snapshots_with_different_excludes_warn(cli_runner: CliRunner, tree: Path, tmp_path: Path) -> None:
    (tree / "app.log").write_text("log\n", encoding="utf-8")
    old, new = tmp_path / "old.sdsnap", tmp_path / "new.sdsnap"
    _snap(cli_runner, old, "--path", str(tree))
    _snap(cli_runner, new, "--path", str(tree), "--exclude", "*.log")

    result = _diff(cli_runner, str(old), str(new), "-o", str(tmp_path / "out.sddiff"), "--json")

    assert result.exit_code == 0, result.output
    assert _envelope(result)["warnings"] == [
        {
            "code": "options_differ",
            "message": "the snapshots were taken with different exclude rules; an entry one rule set leaves "
            "out and the other records is reported as added or deleted",
        }
    ]
    assert _by_rel_path(tmp_path / "out.sddiff")["app.log"]["category"] == "deleted"


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    ("old_args", "new_args", "message"),
    [
        (
            ("--hash", "sha256"),
            ("--hash", "xxh3"),
            "the snapshots hashed file content with different algorithms (old: sha256, new: xxh3); content is "
            "not compared, so a content change may be missed or show only as metadata",
        ),
        (
            (),
            ("--max-hash-size", "1K"),
            "the snapshots were taken with a different hash size limit (old: none, new: 1024 bytes); a file one "
            "of them hashed and the other did not is not compared by content, so a content change may be missed "
            "or show only as metadata",
        ),
    ],
    ids=["hash", "max-hash-size"],
)
def test_snapshots_differing_only_in_a_hash_option_warn_that_content_changes_may_be_missed(
    cli_runner: CliRunner,
    tree: Path,
    tmp_path: Path,
    *,
    old_args: tuple[str, ...],
    new_args: tuple[str, ...],
    message: str,
) -> None:
    old, new = tmp_path / "old.sdsnap", tmp_path / "new.sdsnap"
    _snap(cli_runner, old, "--path", str(tree), *old_args)
    _snap(cli_runner, new, "--path", str(tree), *new_args)

    result = _diff(cli_runner, str(old), str(new), "-o", str(tmp_path / "out.sddiff"), "--json")

    assert result.exit_code == 0, result.output
    assert _envelope(result)["warnings"] == [{"code": "options_differ", "message": message}]


@pytest.mark.os_agnostic
def test_snapshots_differing_only_in_keep_text_under_do_not_warn(
    cli_runner: CliRunner, tree: Path, tmp_path: Path
) -> None:
    old, new = tmp_path / "old.sdsnap", tmp_path / "new.sdsnap"
    _snap(cli_runner, old, "--path", str(tree))
    _snap(cli_runner, new, "--path", str(tree), "--keep-text-under", "1K")

    result = _diff(cli_runner, str(old), str(new), "-o", str(tmp_path / "out.sddiff"), "--json")

    assert result.exit_code == 0, result.output
    assert _envelope(result)["warnings"] == []


@pytest.mark.os_posix
@pytest.mark.skipif(
    sys.platform != "win32" and os.geteuid() == 0, reason="root lists a directory whatever its mode bits say"
)
def test_a_directory_unreadable_in_the_new_snapshot_repeats_the_entry_errors_warning(
    cli_runner: CliRunner, tmp_path: Path
) -> None:
    root = tmp_path / "t"
    keep = root / "keep"
    keep.mkdir(parents=True)
    for index in range(3):
        (keep / f"x{index}").write_text("x\n", encoding="utf-8")
    old, new = tmp_path / "a.sdsnap", tmp_path / "b.sdsnap"
    _snap(cli_runner, old, "--path", str(root))
    keep.chmod(0)
    try:
        _snap(cli_runner, new, "--path", str(root))
    finally:
        keep.chmod(0o700)

    result = _diff(cli_runner, str(old), str(new), "-o", str(tmp_path / "out.sddiff"), "--json")

    assert result.exit_code == 0, result.output
    assert _envelope(result)["warnings"] == [
        {
            "code": "entry_errors",
            "message": "the new snapshot recorded read errors for 1 of its entries (see its error column); "
            "the entries below a directory it could not list are reported as deleted",
        }
    ]
    rows = _by_rel_path(tmp_path / "out.sddiff")
    assert [rows[f"keep/x{index}"]["category"] for index in range(3)] == ["deleted"] * 3


@pytest.mark.os_posix
@pytest.mark.skipif(
    sys.platform != "win32" and os.geteuid() == 0, reason="root stats an entry whatever its directory's mode bits say"
)
def test_an_entry_unreadable_in_one_snapshot_is_metadata_with_error(cli_runner: CliRunner, tmp_path: Path) -> None:
    """A directory readable but not searchable lists its names, but each entry's lstat fails."""
    root = tmp_path / "t"
    directory = root / "d"
    directory.mkdir(parents=True)
    (directory / "f").write_text("x\n", encoding="utf-8")
    old, new = tmp_path / "a.sdsnap", tmp_path / "b.sdsnap"
    directory.chmod(stat.S_IRUSR | stat.S_IWUSR)
    try:
        _snap(cli_runner, old, "--path", str(root))
    finally:
        directory.chmod(0o700)
    _snap(cli_runner, new, "--path", str(root))
    output = tmp_path / "out.sddiff"

    result = _diff(cli_runner, str(old), str(new), "-o", str(output))
    row = _by_rel_path(output)["d/f"]

    assert result.exit_code == 0, result.output
    assert (row["category"], json.loads(row["changed"])) == ("metadata", ["error"])
    assert (row["old_kind"], row["new_kind"]) == ("other", "file")


@pytest.mark.os_agnostic
def test_a_change_between_two_times_beyond_64_bits_is_reported(
    cli_runner: CliRunner, tree: Path, tmp_path: Path
) -> None:
    """Two modification times past 2262 differ: the diff compares them, not only the change time."""
    future = tree / "future.txt"
    future.write_text("x\n", encoding="utf-8")
    set_far_future_mtime_ns(future, YEAR_2300_NS)
    before, after = _before_and_after(cli_runner, tree, tmp_path)
    set_far_future_mtime_ns(future, YEAR_2400_NS)
    _snap(cli_runner, after, "--path", f"t={tree}")
    output = tmp_path / "out.sddiff"

    result = _diff(cli_runner, str(before), str(after), "-o", str(output))

    assert result.exit_code == 0, result.output
    row = _by_rel_path(output)["future.txt"]
    assert row["category"] == "metadata"
    assert {"mtime_ns", "atime_ns"} <= set(json.loads(row["changed"]))
    # The diff's mtime columns hold 64-bit integers; the snapshots keep the exact values.
    assert (row["old_mtime_ns"], row["new_mtime_ns"]) == (None, None)


@pytest.mark.os_agnostic
@pytest.mark.parametrize("side", ["old", "new"])
def test_a_snapshot_of_an_older_schema_is_refused_saying_what_to_do(
    cli_runner: CliRunner, tree: Path, tmp_path: Path, side: str
) -> None:
    before, after = _before_and_after(cli_runner, tree, tmp_path)
    _snap(cli_runner, after, "--path", f"t={tree}")
    refused = before if side == "old" else after
    connection = sqlite3.connect(refused)
    try:
        connection.execute("PRAGMA user_version = 2")
        connection.commit()
    finally:
        connection.close()
    output = tmp_path / "out.sddiff"

    result = _diff(cli_runner, str(before), str(after), "-o", str(output), "--json")

    assert result.exit_code == 1, result.output
    message = json.dumps(_envelope(result))
    assert "snapshot schema version 2 is not supported" in message
    assert "take the snapshot again" in message
    assert not output.exists()


def _folded_rows(runner: CliRunner, tree: Path, directory: Path, change: Callable[[Path], object]) -> list[sqlite3.Row]:
    """Snapshot *tree* with ``--ignore-case`` before and after *change*; return the rows of the diff."""
    before, after, output = (directory / name for name in ("a.sdsnap", "b.sdsnap", "out.sddiff"))
    _snap(runner, before, "--path", f"t={tree}", "--ignore-case")
    change(tree)
    _snap(runner, after, "--path", f"t={tree}", "--ignore-case")
    result = _diff(runner, str(before), str(after), "-o", str(output))
    assert result.exit_code == 0, result.output
    return _rows(output)


def _folded_changes(
    runner: CliRunner, tree: Path, directory: Path, change: Callable[[Path], object]
) -> list[list[Any]]:
    """The path and category of every row :func:`_folded_rows` gives below the root."""
    return [
        [row["rel_path"], row["category"]]
        for row in _folded_rows(runner, tree, directory, change)
        if row["rel_path"] != "." and not _is_absent_or_atime_only(row)
    ]


def _tree_of(tmp_path: Path, *names: str) -> Path:
    tree = tmp_path / "tree"
    tree.mkdir()
    for name in names:
        (tree / name).write_text(f"content of {name!r}\n", encoding="utf-8")
    return tree


@pytest.mark.os_linux
def test_a_file_created_beside_its_case_variant_is_the_added_one(cli_runner: CliRunner, tmp_path: Path) -> None:
    tree = _tree_of(tmp_path, "a")

    rows = _folded_changes(cli_runner, tree, tmp_path, lambda root: _write(root / "A"))

    assert rows == [["A", "added"]]


@pytest.mark.os_linux
def test_a_file_deleted_beside_its_case_variants_is_the_deleted_one(cli_runner: CliRunner, tmp_path: Path) -> None:
    """The third name looks like the two others joined by a separator byte; it did not change."""
    tree = _tree_of(tmp_path, "A", "a", "a\x1fa")

    rows = _folded_changes(cli_runner, tree, tmp_path, lambda root: (root / "A").unlink())

    assert rows == [["A", "deleted"]]


def _write(path: Path) -> None:
    path.write_text("new\n", encoding="utf-8")


def _renamed_changes(rows: list[sqlite3.Row]) -> list[tuple[str, str | None, str, bool]]:
    """``(new path, old path, category, whether the name is a changed field)`` of the rows below the root."""
    return [
        (row["rel_path"], row["old_rel_path"], row["category"], "name" in json.loads(row["changed"]))
        for row in rows
        if row["rel_path"] != "." and not _is_absent_or_atime_only(row)
    ]


@pytest.mark.os_agnostic
def test_a_case_only_rename_of_a_file_is_one_metadata_row(cli_runner: CliRunner, tmp_path: Path) -> None:
    tree = _tree_of(tmp_path, "a", "b")

    rows = _folded_rows(cli_runner, tree, tmp_path, lambda root: (root / "a").rename(root / "A"))

    assert _renamed_changes(rows) == [("A", "a", "metadata", True)]


@pytest.mark.os_agnostic
def test_a_case_only_rename_of_a_folder_with_content_is_one_metadata_row(cli_runner: CliRunner, tmp_path: Path) -> None:
    tree = _tree_of(tmp_path, "b")
    (tree / "Dir" / "sub").mkdir(parents=True)
    (tree / "Dir" / "sub" / "x").write_text("x\n", encoding="utf-8")

    rows = _folded_rows(cli_runner, tree, tmp_path, lambda root: (root / "Dir").rename(root / "dir"))

    assert _renamed_changes(rows) == [("dir", "Dir", "metadata", True)]


@pytest.mark.os_agnostic
def test_another_file_in_the_place_of_a_case_variant_is_modified(cli_runner: CliRunner, tmp_path: Path) -> None:
    """The new file carries the mtime of the old one, as a copy tool leaves it; its file id tells it apart."""
    tree = _tree_of(tmp_path, "a")
    before = (tree / "a").stat()

    def replace_it(root: Path) -> None:
        # Made before the old one goes, so the two cannot get the same file id.
        _write(root / "other")
        (root / "a").unlink()
        (root / "other").rename(root / "A")
        os.utime(root / "A", ns=(before.st_atime_ns, before.st_mtime_ns))

    rows = _folded_rows(cli_runner, tree, tmp_path, replace_it)

    assert _renamed_changes(rows) == [("A", "a", "modified", True)]


@pytest.mark.os_agnostic
def test_a_replaced_file_below_a_renamed_folder_stays_silent(cli_runner: CliRunner, tmp_path: Path) -> None:
    """The file kept its own name and its mtime; the new case of the folder above it does not explain that."""
    tree = _tree_of(tmp_path, "b")
    (tree / "D").mkdir()
    (tree / "D" / "x").write_text("before\n", encoding="utf-8")
    before = (tree / "D" / "x").stat()

    def replace_below_a_rename(root: Path) -> None:
        # Made before the old one goes, so the two cannot get the same file id.
        (root / "D" / "other").write_text("after\n", encoding="utf-8")
        (root / "D" / "other").replace(root / "D" / "x")
        os.utime(root / "D" / "x", ns=(before.st_atime_ns, before.st_mtime_ns))
        (root / "D").rename(root / "d")

    rows = _folded_rows(cli_runner, tree, tmp_path, replace_below_a_rename)

    assert _renamed_changes(rows) == [("d", "D", "metadata", True), ("d/x", "D/x", "silent", False)]


@pytest.mark.os_linux
@pytest.mark.parametrize("both_before", [True, False], ids=["twins-before-and-after", "folder-that-stayed"])
def test_an_unrelated_file_in_a_folder_that_differs_in_case_is_modified(
    cli_runner: CliRunner, tmp_path: Path, *, both_before: bool
) -> None:
    """``D`` stays, ``D/x`` goes and another ``d/x`` with the same time comes: no sign of tampering."""
    tree = _tree_of(tmp_path, "b")
    for folder in ("D", "d") if both_before else ("D",):
        (tree / folder).mkdir()
    (tree / "D" / "x").write_text("before\n", encoding="utf-8")
    before = (tree / "D" / "x").stat()

    def replace_in_the_other_folder(root: Path) -> None:
        (root / "d").mkdir(exist_ok=True)
        # Made before the old one goes, so the two cannot get the same file id.
        (root / "d" / "x").write_text("after\n", encoding="utf-8")
        os.utime(root / "d" / "x", ns=(before.st_atime_ns, before.st_mtime_ns))
        (root / "D" / "x").unlink()

    rows = _folded_rows(cli_runner, tree, tmp_path, replace_in_the_other_folder)

    assert ("d/x", "D/x", "modified", False) in _renamed_changes(rows)


@pytest.mark.os_agnostic
@pytest.mark.parametrize("copied", [False, True], ids=["new-folder", "copied-folder"])
def test_a_file_in_a_folder_made_anew_in_another_case_is_modified(
    cli_runner: CliRunner, tmp_path: Path, *, copied: bool
) -> None:
    """``D`` is gone and ``d`` is another folder, whose ``x`` has other content under the same time."""
    tree = _tree_of(tmp_path, "b")
    (tree / "D").mkdir()
    (tree / "D" / "x").write_text("before\n", encoding="utf-8")
    before = (tree / "D" / "x").stat()

    def replace_the_folder(root: Path) -> None:
        # Made before the old one goes, so neither the folder nor the file can get the same file id.
        if copied:
            shutil.copytree(root / "D", root / "new")
        else:
            (root / "new").mkdir()
        (root / "new" / "x").write_text("after\n", encoding="utf-8")
        os.utime(root / "new" / "x", ns=(before.st_atime_ns, before.st_mtime_ns))
        shutil.rmtree(root / "D")
        (root / "new").rename(root / "d")

    rows = _folded_rows(cli_runner, tree, tmp_path, replace_the_folder)

    assert _renamed_changes(rows) == [("d", "D", "metadata", True), ("d/x", "D/x", "modified", False)]
