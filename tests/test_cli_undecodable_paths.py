"""A path holding an undecodable byte reaches the user in the form the store holds it (``safe_text``).

A POSIX file name can hold a byte that is not UTF-8; Python keeps it as a lone surrogate. Every
path a command prints (its output file, a root, a warning or an error message) is shown as the
six characters of the surrogate's escape, the form ``show`` reads back from a store: never as the
raw byte, a ``?``, or a JSON escape that a reader decodes back into the surrogate.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from cli_text import squeezed
from snapshot_factory import root_info, write_snapshot

from sysdelta.adapters import cli as cli_mod
from sysdelta.composition import build_testing
from sysdelta.domain.enums import EntryKind
from sysdelta.domain.paths import safe_text
from sysdelta.domain.records import FileRecord

if TYPE_CHECKING:
    from click.testing import CliRunner, Result

#: The undecodable directory name as every command shows it.
_SHOWN = "u\\udcffd"

pytestmark = pytest.mark.os_posix


@pytest.fixture
def undecodable(tmp_path: Path) -> Path:
    """A directory whose name holds the byte 0xFF, or a skip where the filesystem refuses it."""
    # fsdecode keeps the undecodable byte as a surrogate, which mkdir encodes back to b"\xff".
    directory = Path(os.fsdecode(os.fsencode(tmp_path) + b"/u\xffd"))
    try:
        directory.mkdir()
    except OSError as exc:
        # APFS and other UTF-8-only filesystems refuse a name that is not valid UTF-8 (EILSEQ).
        pytest.skip(f"this filesystem refuses a name that is not valid UTF-8: {exc}")
    (directory / "a.txt").write_bytes(b"alpha\n")
    return directory


def _invoke(runner: CliRunner, *args: str) -> Result:
    return runner.invoke(cli_mod.cli, list(args), obj=build_testing)


def _envelope(result: Result) -> dict[str, Any]:
    """The parsed ``--json`` document, asserted to hold no lone surrogate anywhere, keys included."""
    document: dict[str, Any] = json.loads(result.stdout)
    # Written back without ASCII escapes, a surrogate the parse produced stays one character.
    text = json.dumps(document, ensure_ascii=False)
    assert [char for char in text if 0xD800 <= ord(char) <= 0xDFFF] == []
    return document


def _data(result: Result) -> dict[str, Any]:
    data: dict[str, Any] = _envelope(result)["data"]
    return data


def _lines(stream: bytes) -> list[bytes]:
    return [line for line in stream.splitlines() if line]


def _snapshot(path: Path) -> Path:
    record = FileRecord(rel_path=".", kind=EntryKind.DIR, mtime_ns=10, atime_ns=10)
    return write_snapshot(path, {root_info("data", "/opt/data"): [record]})


def test_snap_json_reports_the_output_and_the_inside_root_warning_in_the_stored_form(
    cli_runner: CliRunner, undecodable: Path
) -> None:
    output = undecodable / "s.sdsnap"

    result = _invoke(cli_runner, "snap", "-o", str(output), "--path", str(undecodable), "--json")

    assert result.exit_code == 0, result.output
    document = _envelope(result)
    assert _data(result)["output"] == safe_text(str(output))
    (warning,) = document["warnings"]
    assert warning["code"] == "output_inside_root"
    assert _SHOWN in warning["message"]


def test_snap_human_output_shows_the_output_label_and_warning_in_the_stored_form(
    cli_runner: CliRunner, undecodable: Path
) -> None:
    output = undecodable / "s.sdsnap"

    result = _invoke(cli_runner, "snap", "-o", str(output), "--path", str(undecodable))

    assert result.exit_code == 0, result.output
    stdout = _lines(result.stdout_bytes)
    assert stdout[0] == f"Snapshot written: {safe_text(str(output))}".encode()
    assert stdout[1].startswith(f"  {safe_text(str(undecodable))}: ".encode())
    (warning,) = _lines(result.stderr_bytes)
    assert warning.startswith(b"Warning: output ")
    assert _SHOWN.encode() in warning


@pytest.mark.parametrize("as_json", [False, True], ids=["human", "json"])
def test_a_failure_message_shows_the_path_in_the_stored_form(
    cli_runner: CliRunner, undecodable: Path, *, as_json: bool
) -> None:
    output = undecodable / "s.sdsnap"
    output.write_bytes(b"taken")
    json_flag = ("--json",) if as_json else ()
    message = f"{safe_text(str(output))}: the output file exists (use --force to replace it)"

    result = _invoke(cli_runner, "snap", "-o", str(output), "--path", str(undecodable), *json_flag)

    assert result.exit_code == 1, result.output
    if as_json:
        assert _envelope(result)["error"]["message"] == message
    else:
        assert _lines(result.stderr_bytes)[-1] == f"Error: {message}".encode()


@pytest.mark.parametrize("as_json", [False, True], ids=["human", "json"])
def test_diff_reports_its_output_in_the_stored_form(
    cli_runner: CliRunner, tmp_path: Path, undecodable: Path, *, as_json: bool
) -> None:
    old = _snapshot(tmp_path / "old.sdsnap")
    new = _snapshot(tmp_path / "new.sdsnap")
    output = undecodable / "d.sddiff"
    json_flag = ("--json",) if as_json else ()

    result = _invoke(cli_runner, "diff", str(old), str(new), "-o", str(output), *json_flag)

    assert result.exit_code == 0, result.output
    if as_json:
        assert _data(result)["output"] == safe_text(str(output))
    else:
        assert _lines(result.stdout_bytes)[0] == f"Diff written: {safe_text(str(output))}".encode()


@pytest.mark.parametrize("as_json", [False, True], ids=["human", "json"])
def test_export_reports_its_output_in_the_stored_form(
    cli_runner: CliRunner, tmp_path: Path, undecodable: Path, *, as_json: bool
) -> None:
    source = _snapshot(tmp_path / "s.sdsnap")
    output = undecodable / "rows.jsonl"
    json_flag = ("--json",) if as_json else ()

    result = _invoke(cli_runner, "export", str(source), "--format", "jsonl", "-o", str(output), *json_flag)

    assert result.exit_code == 0, result.output
    if as_json:
        assert _data(result)["output"] == safe_text(str(output))
    else:
        assert _lines(result.stdout_bytes) == [f"Exported 1 rows to {safe_text(str(output))}".encode()]


def test_a_usage_error_shows_a_root_argument_in_the_stored_form(
    cli_runner: CliRunner, tmp_path: Path, undecodable: Path
) -> None:
    missing = str(undecodable / "missing")

    result = _invoke(cli_runner, "snap", "-o", str(tmp_path / "s.sdsnap"), "--path", missing)

    assert result.exit_code == 2
    expected = f"--path {safe_text(missing)}: {safe_text(missing)} is not a directory"
    assert squeezed(expected) in squeezed(result.stderr)


def test_a_usage_error_shows_a_diff_input_in_the_stored_form(
    cli_runner: CliRunner, tmp_path: Path, undecodable: Path
) -> None:
    missing = str(undecodable / "old.sdsnap")
    new = _snapshot(tmp_path / "new.sdsnap")

    result = _invoke(cli_runner, "diff", missing, str(new), "-o", str(tmp_path / "d.sddiff"))

    assert result.exit_code == 2
    assert squeezed(f"OLD {safe_text(missing)}: {safe_text(missing)} is not a file") in squeezed(result.stderr)
