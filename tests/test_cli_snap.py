"""The ``snap`` command, driven through the real CLI with real filesystem and store adapters."""

from __future__ import annotations

import dataclasses
import errno
import functools
import json
import os
import sqlite3
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from fs_walk_helpers import set_far_future_times
from lib_layered_config import Config, ConfigError

from sysdelta.adapters import cli as cli_mod
from sysdelta.adapters.cli.main import main
from sysdelta.adapters.fs.content import read_content
from sysdelta.adapters.fs.roots import absolute_path, describe_root, host_facts, is_inside_root
from sysdelta.adapters.fs.walker import make_walker
from sysdelta.adapters.store.snapshot import create_snapshot, open_snapshot
from sysdelta.application.snapshot import SnapshotPorts, take_snapshot
from sysdelta.composition import AppServices, build_production, build_testing
from sysdelta.domain.enums import HashState, SourceKind

if TYPE_CHECKING:
    from collections.abc import Callable, Generator

    from click.testing import CliRunner, Result

    from sysdelta.domain.records import FileRecord, SnapshotMeta

DIGEST_LENGTHS = {"sha256": 64, "xxh3": 32, "blake3": 64}


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    root = tmp_path / "tree"
    (root / "sub").mkdir(parents=True)
    (root / "a.txt").write_text("alpha\n", encoding="utf-8")
    (root / "sub" / "b.txt").write_text("beta\n", encoding="utf-8")
    return root


@pytest.fixture
def output(tmp_path: Path) -> Path:
    return tmp_path / "out.sdsnap"


def _snap(runner: CliRunner, *args: str, obj: Callable[[], AppServices] = build_testing) -> Result:
    return runner.invoke(cli_mod.cli, ["snap", *args], obj=obj)


def _envelope(result: Result) -> dict[str, Any]:
    data: dict[str, Any] = json.loads(result.stdout)
    return data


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


def _flat(text: str) -> str:
    """The text with rich-click's box characters removed and whitespace collapsed.

    A usage error is drawn in a box that wraps at the terminal width, so a long temporary path
    moves the line breaks from machine to machine.
    """
    unboxed = "".join(" " if 0x2500 <= ord(char) <= 0x257F else char for char in text)
    return " ".join(unboxed.split())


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


@pytest.mark.os_agnostic
def test_snap_without_a_root_or_system_is_a_usage_error(cli_runner: CliRunner, output: Path) -> None:
    result = _snap(cli_runner, "-o", str(output))

    assert result.exit_code == 2
    assert "--path" in _flat(result.stderr)
    assert "--system" in _flat(result.stderr)
    assert result.stdout == ""
    assert not output.exists()


@pytest.mark.os_agnostic
def test_path_and_system_together_are_a_usage_error(cli_runner: CliRunner, tree: Path, output: Path) -> None:
    result = _snap(cli_runner, "-o", str(output), "--path", str(tree), "--system", "--json")

    assert result.exit_code == 2
    assert "--path" in _flat(result.stderr)
    assert "--system" in _flat(result.stderr)
    assert result.stdout == ""
    assert not output.exists()


@pytest.mark.os_agnostic
def test_a_missing_output_option_is_a_usage_error(cli_runner: CliRunner, tree: Path) -> None:
    result = _snap(cli_runner, "--path", str(tree))

    assert result.exit_code == 2
    assert "--output" in _flat(result.stderr)


@pytest.mark.os_agnostic
@pytest.mark.parametrize("name", ["a.txt", "missing"])
def test_a_root_that_is_not_a_directory_is_a_usage_error(
    cli_runner: CliRunner, tree: Path, output: Path, name: str
) -> None:
    result = _snap(cli_runner, "-o", str(output), "--path", str(tree / name))

    assert result.exit_code == 2
    assert "is not a directory" in _flat(result.stderr)
    assert not output.exists()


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
    assert "duplicate root label 'x'" in _flat(result.stderr)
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
    assert "--hash" in _flat(result.stderr)
    assert not output.exists()


@pytest.mark.os_agnostic
@pytest.mark.parametrize("option", ["--max-hash-size", "--keep-text-under"])
def test_a_bad_size_is_a_usage_error(cli_runner: CliRunner, tree: Path, output: Path, option: str) -> None:
    result = _snap(cli_runner, "-o", str(output), "--path", str(tree), option, "1.5M")

    assert result.exit_code == 2
    assert option in _flat(result.stderr)
    assert "1.5M" in _flat(result.stderr)
    assert not output.exists()


@pytest.mark.os_agnostic
def test_keep_text_under_is_capped(cli_runner: CliRunner, tree: Path, output: Path) -> None:
    result = _snap(cli_runner, "-o", str(output), "--path", str(tree), "--keep-text-under", "17M")

    assert result.exit_code == 2
    assert "--keep-text-under" in _flat(result.stderr)
    assert "16M" in _flat(result.stderr)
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

    result = _snap(cli_runner, "-o", str(output), "--path", str(tree), "--json")

    assert result.exit_code == 0, result.output
    envelope = _envelope(result)
    assert envelope["ok"] is True
    assert envelope["data"]["entries"] == 4
    stored = _records(output)["a.txt"]
    assert (stored.mtime_ns, stored.atime_ns) == (None, None)
    assert stored.error is None


def _failing_listing(directory: Path) -> Callable[[str], Generator[os.DirEntry[str]]]:
    """A listing that raises EIO in *directory* after its first entry, like a disk error."""
    failing = str(directory)

    def list_directory(path: str) -> Generator[os.DirEntry[str]]:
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
        read_content=read_content,
        create_snapshot=create_snapshot,
        host_facts=host_facts,
        is_inside_root=is_inside_root,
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
        read_content=read_content,
        create_snapshot=create_snapshot,
        host_facts=host_facts,
        is_inside_root=is_inside_root,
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
