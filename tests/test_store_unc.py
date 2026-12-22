"""A store on a UNC path (``\\\\server\\share\\...``): the URI SQLite is given, and the commands on a share.

``Path.as_uri()`` writes a UNC path with its server as the URI authority
(``file://server/share/x.sdsnap``). SQLite refuses every authority but an empty one and
``localhost``, and it drops ``localhost``, so the URI ``\\\\localhost\\C$\\x`` gives opens
``/C$/x`` instead. The store opens such a path with an empty authority and the server as the
first path component, which the Windows build of SQLite opens as the UNC path.
"""

from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from sysdelta.adapters import cli as cli_mod
from sysdelta.adapters.store.connection import sqlite_file_uri
from sysdelta.adapters.store.snapshot import open_snapshot
from sysdelta.composition import build_testing

if TYPE_CHECKING:
    from click.testing import CliRunner, Result


# What ``WindowsPath.as_uri()`` returns on Python 3.15 for these paths (measured on Windows):
# \\server\share\x.sdsnap, \\localhost\C$\t\x.sdsnap, \\127.0.0.1\C$\a b\x%#.sdsnap.
_UNC_URIS = [
    ("file://server/share/x.sdsnap", "file:////server/share/x.sdsnap"),
    ("file://localhost/C%24/t/x.sdsnap", "file:////localhost/C%24/t/x.sdsnap"),
    ("file://127.0.0.1/C%24/a%20b/x%25%23.sdsnap", "file:////127.0.0.1/C%24/a%20b/x%25%23.sdsnap"),
]

# A local path keeps the URI as_uri() wrote: a POSIX path, a drive path, and a POSIX path
# that begins with two slashes (pathlib keeps both).
_LOCAL_URIS = ["file:///opt/x.sdsnap", "file:///C:/a%20b/x%23%3F.sdsnap", "file:////srv2/x.sdsnap"]


@pytest.mark.os_agnostic
@pytest.mark.parametrize(("as_uri", "expected"), _UNC_URIS)
def test_a_unc_uri_gets_an_empty_authority_with_the_server_first_in_the_path(as_uri: str, expected: str) -> None:
    assert sqlite_file_uri(as_uri) == expected


@pytest.mark.os_agnostic
@pytest.mark.parametrize("as_uri", _LOCAL_URIS)
def test_a_local_uri_is_left_as_as_uri_wrote_it(as_uri: str) -> None:
    assert sqlite_file_uri(as_uri) == as_uri


@pytest.mark.os_posix
def test_sqlite_opens_the_rewritten_uri_where_the_authority_form_is_refused(tmp_path: Path) -> None:
    # Built from a POSIX directory, the UNC form as_uri() writes names the first component
    # as the server: /tmp/a/x.sdsnap becomes file://tmp/a/x.sdsnap. POSIX reads the rewritten
    # path //tmp/a/x.sdsnap as /tmp/a/x.sdsnap, so the open must land on that very file.
    target = tmp_path / "x.sdsnap"
    unc_form = "file://" + target.as_uri().removeprefix("file:///")

    with pytest.raises(sqlite3.OperationalError, match="invalid uri authority"):
        sqlite3.connect(unc_form + "?mode=rwc", uri=True)

    connection = sqlite3.connect(sqlite_file_uri(unc_form) + "?mode=rwc", uri=True)
    try:
        connection.execute("CREATE TABLE t (a)")
        connection.commit()
    finally:
        connection.close()
    assert target.is_file()


# --- Windows: the commands on the administrative share \\localhost\C$ -------------------------


@pytest.fixture
def share_dir(tmp_path: Path) -> Path:
    """*tmp_path* spelled through the administrative share: ``C:\\x`` as ``\\\\localhost\\C$\\x``."""
    drive, rest = os.path.splitdrive(str(tmp_path))
    if len(drive) != 2 or drive[1] != ":":
        pytest.skip(f"the test directory {tmp_path} is not on a drive letter")
    shared = Path(f"\\\\localhost\\{drive[0]}$" + rest)
    if not shared.is_dir():
        pytest.skip(f"the administrative share {shared} is not reachable")
    return shared


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    root = tmp_path / "tree"
    root.mkdir()
    (root / "a.txt").write_bytes(b"alpha\n")
    return root


def _run(runner: CliRunner, *args: str) -> Result:
    return runner.invoke(cli_mod.cli, [*args, "--json"], obj=build_testing)


def _envelope(result: Result) -> dict[str, Any]:
    data: dict[str, Any] = json.loads(result.stdout)
    return data


def _names(directory: Path) -> list[str]:
    return sorted(entry.name for entry in directory.iterdir())


@pytest.mark.os_windows
def test_snap_writes_and_reads_a_snapshot_on_a_share(
    cli_runner: CliRunner, tmp_path: Path, share_dir: Path, tree: Path
) -> None:
    output = share_dir / "one.sdsnap"

    result = _run(cli_runner, "snap", "-o", str(output), "--path", str(tree))

    assert result.exit_code == 0, result.output
    # The file the share names is the local one, and the partial file was renamed away.
    assert _names(tmp_path) == ["one.sdsnap", "tree"]
    with open_snapshot(output) as reader:
        assert "a.txt" in {record.rel_path for _label, record in reader.files()}


@pytest.mark.os_windows
def test_snap_on_a_share_refuses_an_existing_output_and_replaces_it_with_force(
    cli_runner: CliRunner, tmp_path: Path, share_dir: Path, tree: Path
) -> None:
    output = share_dir / "one.sdsnap"
    first = _run(cli_runner, "snap", "-o", str(output), "--path", str(tree))
    (tree / "b.txt").write_bytes(b"beta\n")

    refused = _run(cli_runner, "snap", "-o", str(output), "--path", str(tree))
    forced = _run(cli_runner, "snap", "-o", str(output), "--path", str(tree), "--force")

    assert (first.exit_code, refused.exit_code, forced.exit_code) == (0, 1, 0), refused.output + forced.output
    assert _envelope(refused)["error"]["type"] == "OutputExistsError"
    assert _names(tmp_path) == ["one.sdsnap", "tree"]
    with open_snapshot(output) as reader:
        assert "b.txt" in {record.rel_path for _label, record in reader.files()}


@pytest.mark.os_windows
def test_diff_show_and_export_work_on_a_share(
    cli_runner: CliRunner, tmp_path: Path, share_dir: Path, tree: Path
) -> None:
    old, new = share_dir / "old.sdsnap", share_dir / "new.sdsnap"
    diff, csv = share_dir / "d.sddiff", share_dir / "d.csv"
    assert _run(cli_runner, "snap", "-o", str(old), "--path", str(tree)).exit_code == 0
    (tree / "b.txt").write_bytes(b"beta\n")
    assert _run(cli_runner, "snap", "-o", str(new), "--path", str(tree)).exit_code == 0

    diffed = _run(cli_runner, "diff", str(old), str(new), "-o", str(diff))
    shown = _run(cli_runner, "show", str(diff))
    exported = _run(cli_runner, "export", str(diff), "--format", "csv", "-o", str(csv))

    assert (diffed.exit_code, shown.exit_code, exported.exit_code) == (0, 0, 0), (
        diffed.output + shown.output + exported.output
    )
    assert "b.txt" in shown.stdout
    assert "b.txt" in (tmp_path / "d.csv").read_text(encoding="utf-8-sig")
    assert _names(tmp_path) == ["d.csv", "d.sddiff", "new.sdsnap", "old.sdsnap", "tree"]
