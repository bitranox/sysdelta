"""Who may read the files sysdelta writes: a store can hold file contents, ACLs and password hashes."""

from __future__ import annotations

import subprocess
from typing import TYPE_CHECKING

import pytest

from sysdelta.adapters.store.connection import create_partial
from sysdelta.adapters.store.private_file import create_private_file, open_folder, restrict_folder

if TYPE_CHECKING:
    from pathlib import Path

_EVERYONE = "*S-1-1-0"


def _rights(path: Path) -> str:
    """The access list of *path* as SDDL, which names accounts the same in every Windows language."""
    script = f"(Get-Acl -LiteralPath '{path}').Sddl"
    done = subprocess.run(  # noqa: S603 - a path this test made
        ["powershell", "-NoProfile", "-Command", script],  # noqa: S607 - Windows finds its own shell
        capture_output=True,
        check=True,
        encoding="oem",
        errors="replace",
    )
    return done.stdout.strip()


@pytest.mark.os_windows
def test_an_output_in_a_folder_everyone_reads_is_not_readable_by_everyone(tmp_path: Path) -> None:
    subprocess.run(  # noqa: S603 - a path this test made
        ["icacls", str(tmp_path), "/grant", f"{_EVERYONE}:(OI)(CI)(RX)"],  # noqa: S607 - a Windows tool
        capture_output=True,
        check=True,
    )
    plain = tmp_path / "plain.txt"
    plain.write_text("x", encoding="utf-8")
    assert ";;;WD)" in _rights(plain)

    partial = create_partial(tmp_path / "out.sdsnap")
    partial.write_bytes(b"content")
    output = partial.rename(tmp_path / "out.sdsnap")

    rights = _rights(output)
    assert "D:P" in rights
    assert ";;;WD)" not in rights
    assert ";ID;" not in rights
    assert output.read_bytes() == b"content"


@pytest.mark.os_windows
def test_the_partial_file_never_replaces_an_entry(tmp_path: Path) -> None:
    taken = tmp_path / "taken"
    taken.write_bytes(b"mine")
    with pytest.raises(FileExistsError):
        create_private_file(taken)
    assert taken.read_bytes() == b"mine"


@pytest.mark.os_windows
def test_a_missing_folder_is_reported_as_missing(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        create_private_file(tmp_path / "gone" / "file")


@pytest.mark.os_windows
def test_the_rights_go_to_the_folder_that_was_opened_whatever_has_its_name_now(tmp_path: Path) -> None:
    folder = tmp_path / "folder"
    folder.mkdir()
    with open_folder(folder) as opened:
        folder.rename(tmp_path / "moved")
        folder.mkdir()
        before = _rights(folder)
        restrict_folder(opened)

    rights = _rights(tmp_path / "moved")
    assert "D:P" in rights
    assert "(A;OICI;FA;;;SY)" in rights
    assert _rights(folder) == before
