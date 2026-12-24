"""The ``snap`` command, driven through the real CLI with real filesystem and store adapters."""

from __future__ import annotations

import dataclasses
import errno
import functools
import hashlib
import json
import os
import sqlite3
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from cli_text import flat
from fs_walk_helpers import ignore_boundary, ignore_own_entry, ignore_self_path, make_junction, set_far_future_times
from lib_layered_config import Config, ConfigError

from sysdelta.adapters import cli as cli_mod
from sysdelta.adapters.cli.main import main
from sysdelta.adapters.fs.content import ContentReader
from sysdelta.adapters.fs.roots import absolute_path, describe_root, host_facts, is_inside_root
from sysdelta.adapters.fs.walker import make_walker
from sysdelta.adapters.registry.reading import open_registry
from sysdelta.adapters.store.diff import diff_snapshots
from sysdelta.adapters.store.snapshot import create_snapshot, open_snapshot
from sysdelta.application.models import DiffRequest
from sysdelta.application.snapshot import SnapshotPorts, take_snapshot
from sysdelta.composition import AppServices, build_production, build_testing
from sysdelta.domain.enums import HashState, SourceKind

if TYPE_CHECKING:
    from collections.abc import Callable, Generator, Iterator

    from click.testing import CliRunner, Result

    from sysdelta.application.models import WalkedEntry, WalkPlan
    from sysdelta.application.ports import WalkFiles
    from sysdelta.domain.records import FileRecord, OwnEntry, RootInfo, SnapshotMeta

DIGEST_LENGTHS = {"sha256": 64, "xxh3": 32, "blake3": 64}

#: 2023-11-14T22:13:20Z in nanoseconds: a fixed mtime well before any write a test makes.
_OLD_MTIME_NS = 1_700_000_000 * 1_000_000_000


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    root = tmp_path / "tree"
    (root / "sub").mkdir(parents=True)
    # write_bytes, not write_text: text mode writes CRLF on Windows, and the stored text is the file's bytes.
    (root / "a.txt").write_bytes(b"alpha\n")
    (root / "sub" / "b.txt").write_bytes(b"beta\n")
    return root


@pytest.fixture
def output(tmp_path: Path) -> Path:
    return tmp_path / "out.sdsnap"


def _snap(runner: CliRunner, *args: str, obj: Callable[[], AppServices] = build_testing) -> Result:
    return runner.invoke(cli_mod.cli, ["snap", *args], obj=obj)


def _envelope(result: Result) -> dict[str, Any]:
    data: dict[str, Any] = json.loads(result.stdout)
    return data


def _own_names(path: Path) -> set[tuple[str, str]]:
    """The names the snapshot at *path* records as the tool's own, over all its roots, with their roles."""
    with open_snapshot(path) as reader:
        return {
            (entry.rel_path, entry.role.value) for root in reader.roots() for entry in reader.own_entries(root.root_id)
        }


def _meta(path: Path) -> SnapshotMeta:
    with open_snapshot(path) as reader:
        return reader.meta


def _records(path: Path) -> dict[str, FileRecord]:
    with open_snapshot(path) as reader:
        return {record.rel_path: record for _label, record in reader.files()}


def _stored_texts(path: Path) -> dict[str, str | None]:
    """The kept text per entry, read from the table: the snapshot reader never loads it."""
    connection = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
    try:
        texts: dict[str, str | None] = dict(connection.execute("SELECT rel_path, text_content FROM files"))
        return texts
    finally:
        connection.close()


def _row_count(path: Path) -> int:
    connection = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
    try:
        (count,) = connection.execute("SELECT count(*) FROM files").fetchone()
    finally:
        connection.close()
    return int(count)


def _codes(result: Result) -> list[str]:
    return [warning["code"] for warning in _envelope(result)["warnings"]]


@pytest.mark.os_agnostic
def test_snap_writes_a_snapshot_of_a_tree(cli_runner: CliRunner, tree: Path, output: Path) -> None:
    result = _snap(cli_runner, "-o", str(output), "--path", str(tree))

    assert result.exit_code == 0, result.output
    assert _row_count(output) == 4
    assert set(_records(output)) == {".", "a.txt", "sub", "sub/b.txt"}
    lines = result.stdout.splitlines()
    assert lines[0] == f"Snapshot written: {absolute_path(str(output))}"
    assert lines[1] == f"  {_records_label(output)}: 4 entries, 0 errors"


def _records_label(path: Path) -> str:
    with open_snapshot(path) as reader:
        return reader.roots()[0].info.label


@pytest.mark.os_agnostic
def test_snap_json_reports_roots_and_totals(cli_runner: CliRunner, tree: Path, output: Path) -> None:
    result = _snap(cli_runner, "-o", str(output), "--path", str(tree), "--json")

    assert result.exit_code == 0, result.output
    envelope = _envelope(result)
    assert envelope["ok"] is True
    assert envelope["command"] == "snap"
    assert envelope["warnings"] == []
    data = envelope["data"]
    assert set(data) == {"output", "hash", "started_utc", "finished_utc", "entries", "errors", "roots"}
    assert data["output"] == absolute_path(str(output))
    assert data["hash"] == "sha256"
    assert data["entries"] == _row_count(output)
    assert data["errors"] == 0
    (root,) = data["roots"]
    assert set(root) == {
        "label",
        "os_path",
        "source_kind",
        "fs_type",
        "case_insensitive",
        "capabilities",
        "entries",
        "errors",
    }
    assert root["os_path"] == absolute_path(str(tree))
    assert root["source_kind"] == "path"
    assert isinstance(root["case_insensitive"], bool)
    assert root["capabilities"] == sorted(root["capabilities"])
    assert (root["entries"], root["errors"]) == (4, 0)


def _undecodable_root(tmp_path: Path) -> Path:
    """A root directory whose name holds the byte 0xFF, or a skip where the filesystem refuses it."""
    # fsdecode keeps the undecodable byte as a surrogate, which mkdir encodes back to b"\xff".
    root = Path(os.fsdecode(os.fsencode(tmp_path) + b"/u\xffd"))
    try:
        root.mkdir()
    except OSError as exc:
        # APFS and other UTF-8-only filesystems refuse a name that is not valid UTF-8 (EILSEQ).
        pytest.skip(f"this filesystem refuses a name that is not valid UTF-8: {exc}")
    (root / "a.txt").write_bytes(b"alpha\n")
    return root


@pytest.mark.os_posix
def test_snap_json_reports_label_and_os_path_in_the_form_show_reports_them(
    cli_runner: CliRunner, tmp_path: Path, output: Path
) -> None:
    root = _undecodable_root(tmp_path)

    snapped = _snap(cli_runner, "-o", str(output), "--path", str(root), "--json")
    shown = cli_runner.invoke(cli_mod.cli, ["show", str(output), "--json"], obj=build_testing)

    assert snapped.exit_code == 0, snapped.output
    assert shown.exit_code == 0, shown.output
    (reported,) = _envelope(snapped)["data"]["roots"]
    (root_row,) = [row for row in _envelope(shown)["data"]["rows"] if row["rel_path"] == "."]
    assert reported["label"] == root_row["root"]
    assert reported["os_path"] == root_row["path"]
    assert reported["label"].endswith("u\\udcffd")


@pytest.mark.os_agnostic
def test_snap_without_a_root_or_system_is_a_usage_error(cli_runner: CliRunner, output: Path) -> None:
    result = _snap(cli_runner, "-o", str(output))

    assert result.exit_code == 2
    assert "--path" in flat(result.stderr)
    assert "--system" in flat(result.stderr)
    assert result.stdout == ""
    assert not output.exists()


@pytest.mark.os_agnostic
def test_path_and_system_together_are_a_usage_error(cli_runner: CliRunner, tree: Path, output: Path) -> None:
    result = _snap(cli_runner, "-o", str(output), "--path", str(tree), "--system", "--json")

    assert result.exit_code == 2
    assert "--path" in flat(result.stderr)
    assert "--system" in flat(result.stderr)
    assert result.stdout == ""
    assert not output.exists()


@pytest.mark.os_agnostic
def test_a_missing_output_option_is_a_usage_error(cli_runner: CliRunner, tree: Path) -> None:
    result = _snap(cli_runner, "--path", str(tree))

    assert result.exit_code == 2
    assert "--output" in flat(result.stderr)


@pytest.mark.os_agnostic
@pytest.mark.parametrize("name", ["a.txt", "missing"])
def test_a_root_that_is_not_a_directory_is_a_usage_error(
    cli_runner: CliRunner, tree: Path, output: Path, name: str
) -> None:
    result = _snap(cli_runner, "-o", str(output), "--path", str(tree / name))

    assert result.exit_code == 2
    assert "is not a directory" in flat(result.stderr)
    assert not output.exists()


@pytest.mark.os_agnostic
def test_an_empty_root_is_a_usage_error_and_never_the_current_directory(
    cli_runner: CliRunner, tmp_path: Path, output: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The working directory is a small real directory, so an empty value taken as "." would
    # snapshot it (exit 0) instead of the repository the test runs from.
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    (cwd / "f.txt").write_bytes(b"x")
    monkeypatch.chdir(cwd)

    result = _snap(cli_runner, "-o", str(output), "--path", "")

    assert result.exit_code == 2
    assert "the path is empty" in flat(result.stderr)
    assert result.stdout == ""
    assert not output.exists()


@pytest.mark.os_agnostic
def test_a_label_with_an_empty_directory_part_is_a_usage_error(
    cli_runner: CliRunner, tmp_path: Path, output: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # "L=" carries no directory, so it is no label form: the whole value is the path, which
    # names no directory in this working directory.
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    monkeypatch.chdir(cwd)

    result = _snap(cli_runner, "-o", str(output), "--path", "L=")

    assert result.exit_code == 2
    assert "is not a directory" in flat(result.stderr)
    assert result.stdout == ""
    assert not output.exists()


@pytest.mark.os_agnostic
def test_an_empty_output_is_a_usage_error_naming_the_option(
    cli_runner: CliRunner, tree: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # os.path.abspath("") is the working directory, so an empty -o (an unset shell variable)
    # was refused only later, as "the output path is a directory" with exit 1.
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    monkeypatch.chdir(cwd)

    result = _snap(cli_runner, "-o", "", "--path", str(tree))

    assert result.exit_code == 2, result.output
    assert '-o/--output "": the path is empty' in flat(result.stderr)
    assert result.stdout == ""
    assert list(cwd.iterdir()) == []


@pytest.mark.os_agnostic
def test_an_existing_output_is_refused_with_exit_1(cli_runner: CliRunner, tree: Path, output: Path) -> None:
    output.write_bytes(b"keep me")

    human = _snap(cli_runner, "-o", str(output), "--path", str(tree))
    as_json = _snap(cli_runner, "-o", str(output), "--path", str(tree), "--json")

    assert human.exit_code == 1
    assert human.stderr.startswith("Error: ")
    assert human.stdout == ""
    assert as_json.exit_code == 1
    envelope = _envelope(as_json)
    assert envelope["ok"] is False
    assert envelope["command"] == "snap"
    assert envelope["error"]["type"] == "OutputExistsError"
    assert envelope["warnings"] == []
    assert output.read_bytes() == b"keep me"


@pytest.mark.os_agnostic
def test_force_replaces_the_output(cli_runner: CliRunner, tree: Path, output: Path) -> None:
    first = _snap(cli_runner, "-o", str(output), "--path", str(tree))
    (tree / "c.txt").write_text("gamma\n", encoding="utf-8")

    second = _snap(cli_runner, "-o", str(output), "--path", str(tree), "--force")

    assert (first.exit_code, second.exit_code) == (0, 0)
    assert "c.txt" in _records(output)


@pytest.mark.os_agnostic
def test_a_label_can_be_given_with_the_path(cli_runner: CliRunner, tree: Path, output: Path) -> None:
    result = _snap(cli_runner, "-o", str(output), "--path", f"data={tree}")

    assert result.exit_code == 0, result.output
    assert _records_label(output) == "data"
    assert "  data: 4 entries, 0 errors" in result.stdout.splitlines()


@pytest.mark.os_agnostic
def test_two_roots_with_one_label_are_a_usage_error(cli_runner: CliRunner, tree: Path, tmp_path: Path) -> None:
    out_dir = tmp_path / "outdir"
    out_dir.mkdir()

    result = _snap(cli_runner, "-o", str(out_dir / "out.sdsnap"), "--path", f"x={tree}", "--path", f"x={tree / 'sub'}")

    assert result.exit_code == 2
    assert "duplicate root label 'x'" in flat(result.stderr)
    assert list(out_dir.iterdir()) == []


@pytest.mark.os_agnostic
def test_an_output_given_with_dot_dot_is_still_excluded_and_warned(cli_runner: CliRunner, tree: Path) -> None:
    argument = str(tree / "sub" / os.pardir / "out.sdsnap")

    result = _snap(cli_runner, "-o", argument, "--path", str(tree), "--json")

    assert result.exit_code == 0, result.output
    assert _codes(result) == ["output_inside_root"]
    written = Path(absolute_path(argument))
    assert "out.sdsnap" not in _records(written)
    assert _meta(written).self_paths[0] == absolute_path(argument)
    assert os.pardir not in Path(_meta(written).self_paths[0]).parts


@pytest.mark.os_agnostic
def test_a_missing_output_directory_exits_1(cli_runner: CliRunner, tree: Path, tmp_path: Path) -> None:
    target = tmp_path / "nope" / "out.sdsnap"

    human = _snap(cli_runner, "-o", str(target), "--path", str(tree))
    as_json = _snap(cli_runner, "-o", str(target), "--path", str(tree), "--json")

    assert human.exit_code == 1
    assert human.stderr.startswith("Error: ")
    assert as_json.exit_code == 1
    assert _envelope(as_json)["error"]["type"] == "StoreAccessError"
    assert not (tmp_path / "nope").exists()


def _config_factory(base: Callable[[], AppServices], config: Config) -> Callable[[], AppServices]:
    def get_config(**_kwargs: Any) -> Config:
        return config

    return lambda: dataclasses.replace(base(), get_config=get_config)


def _broken_config_factory() -> Callable[[], AppServices]:
    def get_config(**_kwargs: Any) -> Config:
        raise ConfigError("Invalid TOML in /etc/xdg/app/config.toml")

    return lambda: dataclasses.replace(build_testing(), get_config=get_config)


@pytest.mark.os_agnostic
def test_a_broken_configuration_exits_78_before_anything_is_checked(cli_runner: CliRunner, tmp_path: Path) -> None:
    target = tmp_path / "out.sdsnap"

    result = _snap(cli_runner, "-o", str(target), "--path", str(tmp_path / "missing"), obj=_broken_config_factory())

    assert result.exit_code == 78
    assert result.stderr.splitlines() == ["Error: Invalid TOML in /etc/xdg/app/config.toml"]
    assert list(tmp_path.iterdir()) == []


@pytest.mark.os_agnostic
@pytest.mark.parametrize("algorithm", ["sha256", "xxh3", "blake3", "none", "SHA256"])
def test_hash_choices_are_recorded(cli_runner: CliRunner, tree: Path, output: Path, algorithm: str) -> None:
    result = _snap(cli_runner, "-o", str(output), "--path", str(tree), "--hash", algorithm)

    assert result.exit_code == 0, result.output
    name = algorithm.lower()
    assert _meta(output).hash_algorithm.value == name
    record = _records(output)["a.txt"]
    if name == "none":
        assert record.hash_state is HashState.DISABLED
        assert record.content_hash is None
    else:
        assert record.hash_state is HashState.HASHED
        assert record.content_hash is not None
        assert len(record.content_hash) == DIGEST_LENGTHS[name]


@pytest.mark.os_agnostic
def test_an_unknown_hash_is_a_usage_error(cli_runner: CliRunner, tree: Path, output: Path) -> None:
    result = _snap(cli_runner, "-o", str(output), "--path", str(tree), "--hash", "md5")

    assert result.exit_code == 2
    assert "--hash" in flat(result.stderr)
    assert not output.exists()


@pytest.mark.os_agnostic
@pytest.mark.parametrize("option", ["--max-hash-size", "--keep-text-under"])
def test_a_bad_size_is_a_usage_error(cli_runner: CliRunner, tree: Path, output: Path, option: str) -> None:
    result = _snap(cli_runner, "-o", str(output), "--path", str(tree), option, "1.5M")

    assert result.exit_code == 2
    assert option in flat(result.stderr)
    assert "1.5M" in flat(result.stderr)
    assert not output.exists()


@pytest.mark.os_agnostic
@pytest.mark.parametrize("option", ["--max-hash-size", "--keep-text-under"])
def test_a_kelvin_sign_size_suffix_is_a_usage_error(
    cli_runner: CliRunner, tree: Path, output: Path, option: str
) -> None:
    """U+212A KELVIN SIGN is not the K suffix: exit 2 naming the option, never a traceback."""
    result = _snap(cli_runner, "-o", str(output), "--path", str(tree), option, "1" + chr(0x212A))

    assert result.exit_code == 2
    assert option in flat(result.stderr)
    assert "invalid size" in flat(result.stderr)
    assert not output.exists()


@pytest.mark.os_agnostic
def test_keep_text_under_is_capped(cli_runner: CliRunner, tree: Path, output: Path) -> None:
    result = _snap(cli_runner, "-o", str(output), "--path", str(tree), "--keep-text-under", "17M")

    assert result.exit_code == 2
    assert "--keep-text-under" in flat(result.stderr)
    assert "16M" in flat(result.stderr)
    assert not output.exists()


@pytest.mark.os_agnostic
def test_keep_text_under_at_the_cap_is_accepted(cli_runner: CliRunner, tree: Path, output: Path) -> None:
    result = _snap(cli_runner, "-o", str(output), "--path", str(tree), "--keep-text-under", "16M")

    assert result.exit_code == 0, result.output
    assert _meta(output).options.keep_text_under == 16 * 1024 * 1024


@pytest.mark.os_agnostic
def test_keep_text_under_stores_small_text_only(cli_runner: CliRunner, tree: Path, output: Path) -> None:
    (tree / "big.txt").write_text("x" * 100, encoding="utf-8")

    result = _snap(cli_runner, "-o", str(output), "--path", str(tree), "--keep-text-under", "10")

    assert result.exit_code == 0, result.output
    texts = _stored_texts(output)
    assert texts["a.txt"] == "alpha\n"
    assert texts["big.txt"] is None
    assert _meta(output).options.keep_text_under == 10


@pytest.mark.os_agnostic
def test_keep_text_under_keeps_text_of_an_unhashed_file(cli_runner: CliRunner, tree: Path, output: Path) -> None:
    text = "caf" + chr(0xE9) + " " + "x" * 45 + "\n"
    (tree / "c.txt").write_bytes(text.encode("utf-8"))

    result = _snap(
        cli_runner, "-o", str(output), "--path", str(tree), "--max-hash-size", "10", "--keep-text-under", "1K"
    )

    assert result.exit_code == 0, result.output
    assert _records(output)["c.txt"].hash_state is HashState.SKIPPED_SIZE
    assert _stored_texts(output)["c.txt"] == text


@pytest.mark.os_agnostic
def test_exclude_patterns_reach_the_walk(cli_runner: CliRunner, tree: Path, output: Path) -> None:
    result = _snap(cli_runner, "-o", str(output), "--path", str(tree), "--exclude", "sub/", "--exclude", "*.log")

    assert result.exit_code == 0, result.output
    assert set(_records(output)) == {".", "a.txt"}
    assert _meta(output).options.excludes == ("sub/", "*.log")


@pytest.mark.os_agnostic
def test_an_output_inside_the_root_warns_and_is_not_recorded(cli_runner: CliRunner, tree: Path) -> None:
    inside = tree / "out.sdsnap"

    as_json = _snap(cli_runner, "-o", str(inside), "--path", str(tree), "--json")
    human = _snap(cli_runner, "-o", str(inside), "--path", str(tree), "--force")

    assert as_json.exit_code == 0, as_json.output
    assert _codes(as_json) == ["output_inside_root"]
    assert human.exit_code == 0, human.output
    warning_lines = [line for line in human.stderr.splitlines() if line.startswith("Warning: ")]
    assert len(warning_lines) == 1
    assert warning_lines[0].startswith("Warning: output ")
    assert human.stdout.startswith("Snapshot written: ")
    records = _records(inside)
    assert "out.sdsnap" not in records
    assert [name for name in records if name.startswith("out.sdsnap")] == []
    self_paths = _meta(inside).self_paths
    assert self_paths[0] == str(inside)
    assert self_paths[1].startswith(str(inside) + ".")
    assert self_paths[1].endswith(".partial")
    assert _own_names(inside) == {(".", "folder"), ("out.sdsnap", "file")}


@pytest.mark.os_agnostic
def test_an_output_outside_the_root_does_not_warn(cli_runner: CliRunner, tree: Path, output: Path) -> None:
    as_json = _snap(cli_runner, "-o", str(output), "--path", str(tree), "--json")
    human = _snap(cli_runner, "-o", str(output), "--path", str(tree), "--force")

    assert _codes(as_json) == []
    assert "Warning:" not in human.stderr


@pytest.mark.os_agnostic
def test_signatures_is_accepted_and_warns(cli_runner: CliRunner, tree: Path, output: Path) -> None:
    result = _snap(cli_runner, "-o", str(output), "--path", str(tree), "--signatures", "--json")

    assert result.exit_code == 0, result.output
    assert _codes(result) == ["signatures_unavailable"]
    assert _meta(output).options.signatures is True


@pytest.mark.os_agnostic
@pytest.mark.parametrize(("flag", "expected"), [("--ignore-case", True), ("--no-ignore-case", False)])
def test_ignore_case_is_recorded_on_the_root(
    cli_runner: CliRunner, tree: Path, output: Path, flag: str, expected: bool
) -> None:
    result = _snap(cli_runner, "-o", str(output), "--path", str(tree), flag, "--json")

    assert result.exit_code == 0, result.output
    assert _envelope(result)["data"]["roots"][0]["case_insensitive"] is expected
    with open_snapshot(output) as reader:
        assert reader.roots()[0].info.case_insensitive is expected


@pytest.mark.os_agnostic
def test_system_uses_the_system_roots_port(cli_runner: CliRunner, tree: Path, output: Path) -> None:
    def factory() -> AppServices:
        return dataclasses.replace(build_testing(), list_system_roots=lambda: [str(tree)])

    result = _snap(cli_runner, "-o", str(output), "--system", "--json", obj=factory)

    assert result.exit_code == 0, result.output
    with open_snapshot(output) as reader:
        (root,) = reader.roots()
        meta = reader.meta
    assert root.info.source_kind is SourceKind.LIVE
    assert root.info.os_path == absolute_path(str(tree))
    assert meta.options.system is True
    assert meta.options.one_file_system is (sys.platform != "win32")


@pytest.mark.os_posix
@pytest.mark.skipif(
    sys.platform != "win32" and os.geteuid() == 0, reason="root reads a file whatever its mode bits say"
)
def test_unreadable_entries_are_counted_and_do_not_fail_the_run(
    cli_runner: CliRunner, tree: Path, output: Path
) -> None:
    secret = tree / "secret.txt"
    secret.write_text("hidden\n", encoding="utf-8")
    secret.chmod(0)
    try:
        result = _snap(cli_runner, "-o", str(output), "--path", str(tree), "--json")
    finally:
        secret.chmod(0o600)

    assert result.exit_code == 0, result.output
    assert _envelope(result)["data"]["errors"] >= 1
    assert _codes(result) == ["entry_errors"]
    assert _records(output)["secret.txt"].error == "PermissionError"


@pytest.mark.os_agnostic
def test_a_bad_setting_exits_78(cli_runner: CliRunner, tree: Path, output: Path, clear_config_cache: None) -> None:
    result = cli_runner.invoke(
        cli_mod.cli,
        ["--set", "snapshot.hash_workers=0", "snap", "-o", str(output), "--path", str(tree)],
        obj=build_production,
    )

    assert result.exit_code == 78
    assert "snapshot.hash_workers" in result.stderr
    assert result.stderr.startswith("Error: ")
    assert not output.exists()


@pytest.mark.os_agnostic
def test_only_the_snapshot_file_is_left_beside_the_output(cli_runner: CliRunner, tree: Path, tmp_path: Path) -> None:
    out_dir = tmp_path / "outdir"
    out_dir.mkdir()

    result = _snap(cli_runner, "-o", str(out_dir / "out.sdsnap"), "--path", str(tree))

    assert result.exit_code == 0, result.output
    assert [entry.name for entry in out_dir.iterdir()] == ["out.sdsnap"]


@pytest.mark.os_agnostic
def test_the_real_entry_point_returns_the_exit_code(tree: Path, output: Path) -> None:
    good = main(["snap", "-o", str(output), "--path", str(tree)], services_factory=build_testing)
    usage = main(["snap", "-o", str(output.with_name("other.sdsnap"))], services_factory=build_testing)

    assert (good, usage) == (0, 2)


@pytest.mark.os_agnostic
def test_settings_from_the_configuration_reach_the_run(cli_runner: CliRunner, tree: Path, output: Path) -> None:
    config = Config({"snapshot": {"hash_workers": 1, "batch_rows": 1, "read_chunk_bytes": 4096}}, {})
    factory = _config_factory(build_testing, config)

    result = _snap(cli_runner, "-o", str(output), "--path", str(tree), obj=factory)

    assert result.exit_code == 0, result.output
    assert _row_count(output) == 4


@pytest.mark.os_agnostic
def test_production_wiring_takes_a_snapshot(cli_runner: CliRunner, tree: Path, output: Path) -> None:
    services = build_production()

    assert callable(services.take_snapshot)
    assert callable(services.list_system_roots)
    assert _row_count_after(cli_runner, tree, output) == 4


def _row_count_after(runner: CliRunner, tree: Path, output: Path) -> int:
    result = runner.invoke(
        cli_mod.cli,
        ["snap", "-o", str(output), "--path", str(tree)],
        obj=_config_factory(build_production, Config({}, {})),
    )
    assert result.exit_code == 0, result.output
    return _row_count(output)


@pytest.mark.os_agnostic
def test_a_time_beyond_64_bits_does_not_stop_the_snapshot(cli_runner: CliRunner, tree: Path, output: Path) -> None:
    set_far_future_times(tree / "a.txt")
    info = (tree / "a.txt").stat()

    result = _snap(cli_runner, "-o", str(output), "--path", str(tree), "--json")

    assert result.exit_code == 0, result.output
    envelope = _envelope(result)
    assert envelope["ok"] is True
    assert envelope["data"]["entries"] == 4
    stored = _records(output)["a.txt"]
    assert (stored.mtime_ns, stored.atime_ns) == (info.st_mtime_ns, info.st_atime_ns)
    assert (stored.error, stored.hash_state) == (None, HashState.HASHED)


def _failing_listing(directory: Path) -> Callable[[str, tuple[int, int]], Generator[os.DirEntry[str]]]:
    """A listing that raises EIO in *directory* after its first entry, like a disk error."""
    failing = str(directory)

    def list_directory(path: str, _identity: tuple[int, int]) -> Generator[os.DirEntry[str]]:
        with os.scandir(path) as entries:
            for number, entry in enumerate(entries):
                if path == failing and number == 1:
                    raise OSError(errno.EIO, "Input/output error")
                yield entry

    return list_directory


@pytest.mark.os_agnostic
def test_an_error_while_listing_a_directory_is_counted_and_the_run_succeeds(
    cli_runner: CliRunner, tree: Path, output: Path
) -> None:
    (tree / "sub" / "c.txt").write_text("gamma\n", encoding="utf-8")
    ports = SnapshotPorts(
        describe_root=describe_root,
        walk_files=make_walker(list_directory=_failing_listing(tree / "sub")),
        content_reader=ContentReader,
        create_snapshot=create_snapshot,
        host_facts=host_facts,
        is_inside_root=is_inside_root,
        open_registry=open_registry,
    )
    services = dataclasses.replace(build_testing(), take_snapshot=functools.partial(take_snapshot, ports=ports))

    result = _snap(cli_runner, "-o", str(output), "--path", str(tree), "--json", obj=lambda: services)

    assert result.exit_code == 0, result.output
    assert _envelope(result)["data"]["errors"] == 1
    assert _codes(result) == ["entry_errors"]
    records = _records(output)
    assert records["sub"].error == "OSError"
    assert records["a.txt"].error is None


@pytest.mark.os_agnostic
def test_a_directory_on_another_filesystem_is_kept_as_a_row_and_warned(
    cli_runner: CliRunner, tree: Path, output: Path
) -> None:
    (tree / "mnt").mkdir()
    (tree / "mnt" / "hidden.txt").write_text("not walked\n", encoding="utf-8")
    foreign = str(tree / "mnt")

    def device_of(path: str, result: os.stat_result) -> int:
        return result.st_dev + 1 if path == foreign else result.st_dev

    ports = SnapshotPorts(
        describe_root=describe_root,
        walk_files=make_walker(device_of=device_of),
        content_reader=ContentReader,
        create_snapshot=create_snapshot,
        host_facts=host_facts,
        is_inside_root=is_inside_root,
        open_registry=open_registry,
    )
    services = dataclasses.replace(build_testing(), take_snapshot=functools.partial(take_snapshot, ports=ports))

    args = ("-o", str(output), "--path", str(tree), "--one-file-system", "--json")
    result = _snap(cli_runner, *args, obj=lambda: services)

    assert result.exit_code == 0, result.output
    assert _codes(result) == ["mounts_skipped"]
    assert foreign in _envelope(result)["warnings"][0]["message"]
    records = _records(output)
    assert records["mnt"].error is None
    assert "mnt/hidden.txt" not in records


@pytest.mark.os_posix
def test_an_output_spelled_through_a_symlink_into_the_root_warns_and_is_not_recorded(
    cli_runner: CliRunner, tmp_path: Path, tree: Path
) -> None:
    # Creating a symlink on Windows needs a privilege a test cannot assume.
    link = tmp_path / "link"
    link.symlink_to(tree, target_is_directory=True)
    output = link / "out.sdsnap"

    result = _snap(cli_runner, "-o", str(output), "--path", str(tree), "--json")

    assert result.exit_code == 0, result.output
    assert _codes(result) == ["output_inside_root"]
    records = _records(output)
    assert [name for name in records if name.startswith("out.sdsnap")] == []


#: A partial file a killed run to ``out.sdsnap`` left behind: ``<output>.<16 hex>.partial``.
_LEFTOVER = "out.sdsnap.0123456789abcdef.partial"


@pytest.mark.os_agnostic
def test_a_leftover_partial_beside_the_output_is_warned_of_and_kept(
    cli_runner: CliRunner, tree: Path, output: Path
) -> None:
    leftover = output.with_name(_LEFTOVER)
    leftover.write_bytes(b"half a store")

    result = _snap(cli_runner, "-o", str(output), "--path", str(tree), "--json")

    assert result.exit_code == 0, result.output
    assert _codes(result) == ["leftover_partials"]
    assert str(leftover) in _envelope(result)["warnings"][0]["message"]
    assert leftover.read_bytes() == b"half a store"
    assert sorted(entry.name for entry in output.parent.iterdir() if entry.name.startswith("out.")) == [
        "out.sdsnap",
        _LEFTOVER,
    ]


@pytest.mark.os_agnostic
def test_a_leftover_partial_inside_the_root_is_recorded_and_warned_of(cli_runner: CliRunner, tree: Path) -> None:
    # A file named like a partial file is recorded: anyone who may write into the root could
    # otherwise hide a file from the snapshot by giving it such a name.
    output = tree / "out.sdsnap"
    (tree / _LEFTOVER).write_bytes(b"half a store")

    result = _snap(cli_runner, "-o", str(output), "--path", str(tree), "--json")

    assert result.exit_code == 0, result.output
    assert _codes(result) == ["output_inside_root", "leftover_partials"]
    assert [name for name in _records(output) if name.startswith("out.sdsnap")] == [_LEFTOVER]
    assert _records(output)[_LEFTOVER].size == len(b"half a store")


@pytest.mark.os_agnostic
def test_a_directory_named_like_a_partial_file_is_recorded_and_not_warned_of(cli_runner: CliRunner, tree: Path) -> None:
    output = tree / "out.sdsnap"
    (tree / _LEFTOVER).mkdir()
    (tree / _LEFTOVER / "inner.txt").write_bytes(b"inner\n")

    result = _snap(cli_runner, "-o", str(output), "--path", str(tree), "--json")

    assert result.exit_code == 0, result.output
    assert _codes(result) == ["output_inside_root"]
    assert [name for name in _records(output) if name.startswith("out.sdsnap")] == [
        _LEFTOVER,
        f"{_LEFTOVER}/inner.txt",
    ]


def _walker_acting_after(rel_path: str, action: Callable[[], None]) -> WalkFiles:
    """The real walker, running *action* once it has described *rel_path* and before the row is read.

    The use case reads a file only after the walker has handed its row over, so a change made
    here is the race of a live filesystem between the walker's ``lstat`` and the content read,
    made exact.
    """
    inner = make_walker()

    def walk(
        root: RootInfo,
        *,
        plan: WalkPlan,
        on_boundary: Callable[[str], None] = ignore_boundary,
        on_self_path: Callable[[str, str], None] = ignore_self_path,
        on_own_entry: Callable[[OwnEntry], None] = ignore_own_entry,
    ) -> Iterator[WalkedEntry]:
        for item in inner(
            root, plan=plan, on_boundary=on_boundary, on_self_path=on_self_path, on_own_entry=on_own_entry
        ):
            if item.record.rel_path == rel_path:
                action()
            yield item

    return walk


def _services_walking_with(walker: WalkFiles) -> AppServices:
    ports = SnapshotPorts(
        describe_root=describe_root,
        walk_files=walker,
        content_reader=ContentReader,
        create_snapshot=create_snapshot,
        host_facts=host_facts,
        is_inside_root=is_inside_root,
        open_registry=open_registry,
    )
    return dataclasses.replace(build_testing(), take_snapshot=functools.partial(take_snapshot, ports=ports))


@pytest.mark.os_agnostic
@pytest.mark.parametrize(("force", "error_type"), [(True, "StoreAccessError"), (False, "OutputExistsError")])
def test_a_failed_final_placement_keeps_the_finished_snapshot_and_the_next_run_warns_of_it(
    cli_runner: CliRunner, tree: Path, output: Path, force: bool, error_type: str
) -> None:
    # A directory appears at the output during the walk: the finished snapshot cannot take its
    # name, with --force (the rename fails) or without (the name is taken). Exit code as before.
    services = _services_walking_with(_walker_acting_after("a.txt", output.mkdir))
    args = ("-o", str(output), "--path", str(tree), "--json", *(("--force",) if force else ()))

    failed = _snap(cli_runner, *args, obj=lambda: services)

    assert failed.exit_code == 1, failed.output
    error = _envelope(failed)["error"]
    kept = [entry for entry in output.parent.iterdir() if entry.name.startswith("out.sdsnap.")]
    assert len(kept) == 1
    assert (error["type"], f"the finished snapshot is kept as {kept[0]}" in error["message"]) == (error_type, True)
    assert "a.txt" in _records(kept[0])

    output.rmdir()
    next_run = _snap(cli_runner, "-o", str(output), "--path", str(tree), "--json")

    assert next_run.exit_code == 0, next_run.output
    assert _codes(next_run) == ["leftover_partials"]
    assert str(kept[0]) in _envelope(next_run)["warnings"][0]["message"]
    assert kept[0].exists()


@pytest.mark.os_agnostic
def test_a_finished_snapshot_kept_inside_the_root_is_recorded_by_the_next_run_and_self_in_diff(
    cli_runner: CliRunner, tree: Path, tmp_path: Path
) -> None:
    before = tmp_path / "before.sdsnap"
    assert _snap(cli_runner, "-o", str(before), "--path", f"t={tree}").exit_code == 0
    output = tree / "out.sdsnap"
    services = _services_walking_with(_walker_acting_after("a.txt", output.mkdir))
    failed = _snap(cli_runner, "-o", str(output), "--path", f"t={tree}", "--json", obj=lambda: services)
    assert failed.exit_code == 1, failed.output
    (kept,) = [entry for entry in tree.iterdir() if entry.name.startswith("out.sdsnap.")]
    output.rmdir()

    after = _snap(cli_runner, "-o", str(output), "--path", f"t={tree}", "--json")
    diff = tmp_path / "out.sddiff"
    compared = cli_runner.invoke(
        cli_mod.cli, ["diff", str(before), str(output), "-o", str(diff), "--json"], obj=build_testing
    )

    assert (after.exit_code, compared.exit_code) == (0, 0), after.output + compared.output
    assert [name for name in _records(output) if name.startswith("out.sdsnap")] == [kept.name]
    assert _categories_by_rel_path(diff)[kept.name] == "self"
    assert _envelope(compared)["data"]["summary"]["added"] == 0


def _categories_by_rel_path(diff: Path) -> dict[str, str]:
    connection = sqlite3.connect(diff.as_uri() + "?mode=ro", uri=True)
    try:
        rows: dict[str, str] = dict(connection.execute("SELECT rel_path, category FROM changes"))
        return rows
    finally:
        connection.close()


@pytest.mark.os_agnostic
def test_a_file_appended_to_between_the_walk_and_the_read_is_not_reported_silent(
    cli_runner: CliRunner, tmp_path: Path
) -> None:
    root = tmp_path / "t"
    root.mkdir()
    log = root / "app.log"
    log.write_bytes(b"x" * 64)
    os.utime(log, ns=(_OLD_MTIME_NS, _OLD_MTIME_NS))
    first, second, diff = tmp_path / "1.sdsnap", tmp_path / "2.sdsnap", tmp_path / "1-2.sddiff"
    assert _snap(cli_runner, "-o", str(first), "--path", str(root)).exit_code == 0

    def append() -> None:
        with log.open("ab") as out:
            out.write(b"y" * 16)

    services = _services_walking_with(_walker_acting_after("app.log", append))
    result = _snap(cli_runner, "-o", str(second), "--path", str(root), obj=lambda: services)
    assert result.exit_code == 0, result.output
    diff_snapshots(DiffRequest(old=first, new=second, output=diff, tool_version="0.0.0"))

    categories = _categories_by_rel_path(diff)
    assert categories.get("app.log") != "silent", categories
    record = _records(second)["app.log"]
    assert (record.hash_state, record.error, record.content_hash) == (HashState.ERROR, "FileChangedError", None)


def _walker_moving_to_another_device(rel_path: str) -> WalkFiles:
    """The real walker, handing *rel_path* over with a device one above the one it read.

    That is the walk of a file whose inode number turns up again on another filesystem by the
    time it is read, as after a mount over its directory: inode, size and mtime all match.
    """
    inner = make_walker()

    def walk(
        root: RootInfo,
        *,
        plan: WalkPlan,
        on_boundary: Callable[[str], None] = ignore_boundary,
        on_self_path: Callable[[str, str], None] = ignore_self_path,
        on_own_entry: Callable[[OwnEntry], None] = ignore_own_entry,
    ) -> Iterator[WalkedEntry]:
        for item in inner(
            root, plan=plan, on_boundary=on_boundary, on_self_path=on_self_path, on_own_entry=on_own_entry
        ):
            if item.record.rel_path == rel_path and item.device is not None:
                yield dataclasses.replace(item, device=item.device + 1)
            else:
                yield item

    return walk


@pytest.mark.os_agnostic
def test_a_file_whose_device_differs_from_the_walked_one_is_stored_as_replaced(
    cli_runner: CliRunner, tmp_path: Path
) -> None:
    root = tmp_path / "t"
    root.mkdir()
    (root / "moved.txt").write_bytes(b"moved\n")
    (root / "kept.txt").write_bytes(b"kept\n")
    output = tmp_path / "out.sdsnap"
    services = _services_walking_with(_walker_moving_to_another_device("moved.txt"))

    result = _snap(cli_runner, "-o", str(output), "--path", str(root), obj=lambda: services)

    assert result.exit_code == 0, result.output
    records = _records(output)
    moved = records["moved.txt"]
    assert (moved.hash_state, moved.error, moved.content_hash) == (HashState.ERROR, "FileReplacedError", None)
    kept = records["kept.txt"]
    assert (kept.hash_state, kept.content_hash) == (HashState.HASHED, hashlib.sha256(b"kept\n").hexdigest())


@pytest.mark.os_posix
def test_a_parent_swapped_for_a_symlink_before_the_read_does_not_hash_the_file_behind_it(
    cli_runner: CliRunner, tmp_path: Path, output: Path
) -> None:
    # Creating a symlink on Windows needs a privilege a test cannot assume. The file outside
    # has the same size and mtime as the one recorded, so only its identity tells them apart.
    root = tmp_path / "t"
    (root / "sub").mkdir(parents=True)
    inside = root / "sub" / "f.txt"
    inside.write_bytes(b"inside\n")
    elsewhere = tmp_path / "outside"
    elsewhere.mkdir()
    secret = b"secret\n"
    (elsewhere / "f.txt").write_bytes(secret)
    for path in (inside, elsewhere / "f.txt"):
        os.utime(path, ns=(_OLD_MTIME_NS, _OLD_MTIME_NS))

    def swap_parent() -> None:
        (root / "sub").rename(tmp_path / "moved-away")
        (root / "sub").symlink_to(elsewhere, target_is_directory=True)

    services = _services_walking_with(_walker_acting_after("sub/f.txt", swap_parent))
    args = ("-o", str(output), "--path", str(root), "--keep-text-under", "1024")
    result = _snap(cli_runner, *args, obj=lambda: services)
    assert result.exit_code == 0, result.output

    record = _records(output)["sub/f.txt"]
    assert record.content_hash != hashlib.sha256(secret).hexdigest()
    assert (record.hash_state, record.error, record.content_hash) == (HashState.ERROR, "FileReplacedError", None)
    assert _stored_texts(output)["sub/f.txt"] is None


@pytest.mark.os_windows
def test_a_junction_below_the_root_is_named_in_mounts_skipped(
    cli_runner: CliRunner, tmp_path: Path, tree: Path, output: Path
) -> None:
    (tmp_path / "elsewhere").mkdir()
    (tmp_path / "elsewhere" / "inside.txt").write_bytes(b"x\n")
    joined = tree / "joined"
    make_junction(joined, tmp_path / "elsewhere")

    result = _snap(cli_runner, "-o", str(output), "--path", str(tree), "--json")

    assert result.exit_code == 0, result.output
    assert _codes(result) == ["mounts_skipped"]
    message = _envelope(result)["warnings"][0]["message"]
    assert message == (
        f"1 directory lies on another filesystem or is a Windows reparse point (a mounted volume, a "
        f"junction) and was not descended into: {joined}; give each as its own --path root to include it"
    )
    assert "joined/inside.txt" not in _records(output)
