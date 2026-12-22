"""Final placement of a written store or export: a file that appears at the output during the run.

``prepare_output`` checks the output before the work; the rename at the end runs much later. These
tests create the output in between, through the ``write`` callable that ``write_via_partial``
hands the partial file to, which is where diff and export write their content.
"""

from __future__ import annotations

import errno
import os
import sys
from typing import TYPE_CHECKING

import pytest

from sysdelta.adapters.store.connection import prepare_output, write_via_partial
from sysdelta.domain.errors import OutputExistsError

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path


def _write_and_intrude(output: Path) -> Callable[[Path], str]:
    """A writer that fills the partial file after another program created *output*."""

    def write(partial: Path) -> str:
        output.write_bytes(b"appeared meanwhile")
        partial.write_bytes(b"the new content")
        return "written"

    return write


def _names(directory: Path) -> list[str]:
    return sorted(entry.name for entry in directory.iterdir())


@pytest.mark.os_agnostic
def test_an_output_that_appears_during_the_write_is_refused_without_force(tmp_path: Path) -> None:
    output = tmp_path / "out.sddiff"
    target = prepare_output(output, force=False)
    with pytest.raises(OutputExistsError, match="--force") as caught:
        write_via_partial(target, _write_and_intrude(output), what="diff")
    assert str(output) in str(caught.value)
    assert output.read_bytes() == b"appeared meanwhile"
    assert _names(tmp_path) == ["out.sddiff"]


@pytest.mark.os_agnostic
def test_force_replaces_an_output_that_appears_during_the_write(tmp_path: Path) -> None:
    output = tmp_path / "out.csv"
    target = prepare_output(output, force=True)
    assert write_via_partial(target, _write_and_intrude(output), what="export") == "written"
    assert output.read_bytes() == b"the new content"
    assert _names(tmp_path) == ["out.csv"]


@pytest.mark.os_agnostic
def test_a_free_output_is_placed_under_one_name_only(tmp_path: Path) -> None:
    # Without force the file gets the output name by a link on POSIX; the partial name must go.
    output = tmp_path / "out.csv"

    def write(partial: Path) -> str:
        partial.write_bytes(b"content")
        return "written"

    assert write_via_partial(prepare_output(output, force=False), write, what="export") == "written"
    assert output.read_bytes() == b"content"
    assert _names(tmp_path) == ["out.csv"]
    assert output.stat().st_nlink == 1


def _no_hard_links(_source: object, _target: object) -> None:
    # What FAT, exFAT and many SMB mounts answer to link(2).
    raise PermissionError(errno.EPERM, "Operation not permitted")


@pytest.mark.os_posix
@pytest.mark.skipif(sys.platform == "win32", reason="Windows places through os.rename, never os.link")
def test_without_hard_links_a_free_output_is_still_placed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(os, "link", _no_hard_links)
    output = tmp_path / "out.csv"

    def write(partial: Path) -> str:
        partial.write_bytes(b"content")
        return "written"

    assert write_via_partial(prepare_output(output, force=False), write, what="export") == "written"
    assert output.read_bytes() == b"content"
    assert _names(tmp_path) == ["out.csv"]


@pytest.mark.os_posix
@pytest.mark.skipif(sys.platform == "win32", reason="Windows places through os.rename, never os.link")
def test_without_hard_links_an_output_that_appeared_is_still_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(os, "link", _no_hard_links)
    output = tmp_path / "out.sddiff"
    target = prepare_output(output, force=False)
    with pytest.raises(OutputExistsError, match="--force"):
        write_via_partial(target, _write_and_intrude(output), what="diff")
    assert output.read_bytes() == b"appeared meanwhile"
    assert _names(tmp_path) == ["out.sddiff"]


@pytest.mark.os_posix
@pytest.mark.skipif(sys.platform == "win32", reason="creating a symbolic link on Windows needs a privilege")
def test_a_dangling_link_at_the_output_is_refused_before_the_work_without_force(tmp_path: Path) -> None:
    # The final placement without force refuses any taken name; the check before the work agrees.
    output = tmp_path / "out.sdsnap"
    output.symlink_to(tmp_path / "missing")
    with pytest.raises(OutputExistsError, match="--force"):
        prepare_output(output, force=False)
    assert prepare_output(output, force=True).path == output
