r"""The registry options of ``snap``, driven through the real CLI with hive files built by the tests."""

from __future__ import annotations

import dataclasses
import json
import sys
from typing import TYPE_CHECKING, Any

import pytest
from cli_text import flat
from hive_builder import HiveBuilder, K, V
from lib_layered_config import Config
from snapshot_fakes import FakeReading, Harness

from sysdelta.adapters import cli as cli_mod
from sysdelta.adapters.cli.running_programs import running_programs
from sysdelta.adapters.store.view import open_store
from sysdelta.application.models import HiveRequest, RegistryRequest, RowQuery
from sysdelta.application.snapshot import take_snapshot
from sysdelta.composition import build_testing

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping
    from pathlib import Path

    from click.testing import CliRunner, Result

    from sysdelta.application.models import SnapshotRequest, SnapshotResult
    from sysdelta.composition import AppServices

pytestmark = pytest.mark.os_agnostic

SOFTWARE = "HKLM\\SOFTWARE"


def _hive(path: Path, data: bytes = b"\1\0\0\0") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    tree = K("ROOT", values=(V("n", data, 4),), subkeys=(K("App", values=(V("Big", b"x" * 100, 3),)),))
    path.write_bytes(HiveBuilder().build(tree).data)
    return path


def _snap(runner: CliRunner, *args: str, obj: Callable[[], AppServices] = build_testing) -> Result:
    return runner.invoke(cli_mod.cli, ["snap", *args], obj=obj)


def _rows(path: Path) -> list[Mapping[str, object]]:
    view = open_store(path)
    try:
        return [dict(row) for row in view.rows(RowQuery())]
    finally:
        view.close()


def _recording(config: dict[str, object] | None = None) -> tuple[Harness, Callable[[], AppServices]]:
    """Services whose use case records the registry request instead of reading one."""
    harness = Harness(reading=FakeReading())

    def record(request: SnapshotRequest) -> SnapshotResult:
        return take_snapshot(request, ports=harness.ports())

    def get_config(**_options: object) -> Config:
        return Config(config or {}, {})

    def services() -> AppServices:
        return dataclasses.replace(build_testing(), take_snapshot=record, get_config=get_config)

    return harness, services


def test_a_hive_alone_is_a_snapshot(cli_runner: CliRunner, tmp_path: Path) -> None:
    hive, output = _hive(tmp_path / "soft.hiv"), tmp_path / "out.sdsnap"
    result = _snap(cli_runner, "-o", str(output), "--hive", f"{SOFTWARE}={hive}", "--json")

    assert result.exit_code == 0, result.stderr
    data: dict[str, Any] = json.loads(result.stdout)["data"]
    assert [(root["label"], root["source_kind"], root["entries"]) for root in data["roots"]] == [(SOFTWARE, "hive", 4)]
    assert [(row["path"], row["value_name"], row["data"]) for row in _rows(output)] == [
        (SOFTWARE, None, None),
        (SOFTWARE, "n", "1"),
        (SOFTWARE + "\\App", None, None),
        (SOFTWARE + "\\App", "Big", "hex:" + "78" * 100),
    ]


def test_files_and_several_hives_go_into_one_snapshot(cli_runner: CliRunner, tmp_path: Path) -> None:
    one, two = _hive(tmp_path / "h" / "one.hiv"), _hive(tmp_path / "h" / "a=b.hiv")
    output = tmp_path / "out.sdsnap"
    result = _snap(
        cli_runner, "-o", str(output), "--path", f"data={one.parent}", "--hive", f"one={one}", "--hive", f"two={two}"
    )
    assert result.exit_code == 0, result.stderr
    assert {row["root"] for row in _rows(output)} == {"data", "one", "two"}


def test_a_windows_folder_gives_its_hives(cli_runner: CliRunner, tmp_path: Path) -> None:
    _hive(tmp_path / "disk" / "Windows" / "System32" / "config" / "SOFTWARE")
    output = tmp_path / "out.sdsnap"
    result = _snap(cli_runner, "-o", str(output), "--windows-root", str(tmp_path / "disk"))
    assert result.exit_code == 0, result.stderr
    assert {row["root"] for row in _rows(output)} == {SOFTWARE}
    assert "HKLM\\SYSTEM: no hive read" in flat(result.stderr)


def test_the_diff_of_two_hives_shows_the_changed_value(cli_runner: CliRunner, tmp_path: Path) -> None:
    for name, data in (("old", b"\1\0\0\0"), ("new", b"\2\0\0\0")):
        hive = _hive(tmp_path / f"{name}.hiv", data)
        assert _snap(cli_runner, "-o", str(tmp_path / name), "--hive", f"{SOFTWARE}={hive}").exit_code == 0
    args = ["diff", str(tmp_path / "old"), str(tmp_path / "new"), "-o", str(tmp_path / "out.sddiff")]
    assert cli_runner.invoke(cli_mod.cli, args, obj=build_testing).exit_code == 0
    assert [(row["value_name"], row["old_data"], row["new_data"]) for row in _rows(tmp_path / "out.sddiff")] == [
        ("n", "1", "2")
    ]


@pytest.mark.parametrize(
    ("args", "said"),
    [
        (["--registry", "--hive", "a=/tmp/x"], "--registry, --hive and --windows-root exclude each other"),
        (["--registry", "--windows-root", "/tmp"], "--registry, --hive and --windows-root exclude each other"),
        (["--hive", "a=/tmp/x", "--windows-root", "/tmp"], "--registry, --hive and --windows-root exclude each other"),
        (["--protected-hives", "--hive", "a=/tmp/x"], "--protected-hives needs --registry"),
        (["--protected-hives"], "--protected-hives needs --registry"),
        (["--hive", "/tmp/x"], "--hive /tmp/x: give it as NAME=FILE"),
        (["--hive", "=/tmp/x"], "--hive =/tmp/x: give it as NAME=FILE"),
        (["--hive", "a="], "--hive a=: give it as NAME=FILE"),
        (["--hive", "a\x1b=/tmp/x"], "--hive a\\x1b=/tmp/x: the name holds control characters"),
        (["--windows-root", ""], '--windows-root "": the path is empty'),
        ([], "--registry"),
    ],
)
def test_wrong_registry_options_are_usage_errors(
    cli_runner: CliRunner, tmp_path: Path, args: list[str], said: str
) -> None:
    result = _snap(cli_runner, "-o", str(tmp_path / "out.sdsnap"), *args)
    assert result.exit_code == 2
    assert said in flat(result.stderr)
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("args", [["--hive", "a={}/none"], ["--windows-root", "{}"]])
def test_a_registry_that_cannot_be_read_is_a_usage_error_and_leaves_no_output(
    cli_runner: CliRunner, tmp_path: Path, args: list[str]
) -> None:
    result = _snap(cli_runner, "-o", str(tmp_path / "out.sdsnap"), *(arg.format(tmp_path) for arg in args))
    assert result.exit_code == 2
    assert list(tmp_path.iterdir()) == []


def test_two_hives_of_one_name_are_a_usage_error(cli_runner: CliRunner, tmp_path: Path) -> None:
    hive = _hive(tmp_path / "x.hiv")
    result = _snap(cli_runner, "-o", str(tmp_path / "o"), "--hive", f"a={hive}", "--hive", f"a={hive}")
    assert (result.exit_code, "two hives have the name a" in flat(result.stderr)) == (2, True)


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has a running registry to read")
def test_the_running_registry_elsewhere_is_a_usage_error_naming_the_offline_options(
    cli_runner: CliRunner, tmp_path: Path
) -> None:
    result = _snap(cli_runner, "-o", str(tmp_path / "o"), "--registry")
    assert result.exit_code == 2
    assert "read its files with --hive or --windows-root" in flat(result.stderr)


def test_the_options_reach_the_request(cli_runner: CliRunner, tmp_path: Path) -> None:
    harness, services = _recording()
    output = str(tmp_path / "o")
    for args in (
        ["--registry"],
        ["--registry", "--protected-hives"],
        ["--hive", f"a={tmp_path / 'x'}"],
        ["--windows-root", str(tmp_path / "sub" / "..")],
    ):
        assert _snap(cli_runner, "-o", output, *args, obj=services).exit_code == 0
    assert harness.registry_asked == [
        RegistryRequest(live=True),
        RegistryRequest(live=True, protected_hives=True),
        RegistryRequest(hives=(HiveRequest(label="a", path=str(tmp_path / "x")),)),
        RegistryRequest(windows_root=str(tmp_path)),
    ]


def test_the_data_limit_comes_from_the_configuration(cli_runner: CliRunner, tmp_path: Path) -> None:
    harness, services = _recording({"registry": {"keep_data_max_bytes": 16}})
    assert _snap(cli_runner, "-o", str(tmp_path / "o"), "--registry", obj=services).exit_code == 0
    assert [request.keep_data_max_bytes for request in harness.registry_asked] == [16]


def test_a_wrong_data_limit_stops_the_run(cli_runner: CliRunner, tmp_path: Path) -> None:
    harness, services = _recording({"registry": {"keep_data_max_bytes": -1}})
    result = _snap(cli_runner, "-o", str(tmp_path / "o"), "--registry", obj=services)
    assert result.exit_code == 78
    assert "registry.keep_data_max_bytes: " in flat(result.stderr)
    assert harness.registry_asked == []


def test_a_snapshot_names_the_programs_that_took_it(cli_runner: CliRunner, tmp_path: Path) -> None:
    """On Windows there is at least one; elsewhere none is noted, so none is named."""
    harness, services = _recording()
    result = _snap(cli_runner, "-o", str(tmp_path / "s"), "--hive", f"H={_hive(tmp_path / 'h')}", obj=services)
    assert result.exit_code == 0, result.output
    assert harness.sink is not None
    assert harness.sink.meta is not None
    assert harness.sink.meta.self_programs == running_programs()
    assert bool(running_programs()) == (sys.platform == "win32")
