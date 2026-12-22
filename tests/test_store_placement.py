"""Final placement of a written store or export: a file that appears at the output during the run.

``prepare_output`` checks the output before the work; the rename at the end runs much later. These
tests create the output in between, through the ``write`` callable that ``write_via_partial``
hands the partial file to, which is where diff and export write their content.

When only that last step fails, the finished partial file is kept and its path is named in the
error, so a long run's work is not lost; a failure before the content is complete still removes it.
"""

from __future__ import annotations

import errno
import os
import sys
from typing import TYPE_CHECKING

import pytest

from sysdelta.adapters.store.connection import prepare_output, write_via_partial
from sysdelta.domain.errors import OutputExistsError, StoreAccessError
from sysdelta.domain.paths import partial_owner, safe_text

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


def _kept_partial(output: Path) -> Path:
    """The one partial file of *output* in its directory; the output itself is the only other entry."""
    partials = [entry for entry in output.parent.iterdir() if partial_owner(entry.name) == output.name]
    assert len(partials) == 1, _names(output.parent)
    assert _names(output.parent) == sorted([output.name, partials[0].name])
    return partials[0]


def _write_and_block(output: Path) -> Callable[[Path], str]:
    """A writer that fills the partial file after a directory appeared at *output*.

    A directory cannot be replaced by a file, with or without force, on any platform: the rename
    fails (``IsADirectoryError`` on POSIX, ``PermissionError`` on Windows) after the content is
    complete, the same position as a Windows rename refused because the old output is open.
    """

    def write(partial: Path) -> str:
        output.mkdir()
        partial.write_bytes(b"the new content")
        return "written"

    return write


@pytest.mark.os_agnostic
def test_an_output_that_appears_during_the_write_is_refused_without_force(tmp_path: Path) -> None:
    output = tmp_path / "out.sddiff"
    target = prepare_output(output, force=False)
    with pytest.raises(OutputExistsError, match="--force") as caught:
        write_via_partial(target, _write_and_intrude(output), what="diff")
    assert str(output) in str(caught.value)
    assert output.read_bytes() == b"appeared meanwhile"
    kept = _kept_partial(output)
    assert kept.read_bytes() == b"the new content"
    assert f"the finished diff is kept as {kept}" in str(caught.value)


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
    with pytest.raises(OutputExistsError, match="--force") as caught:
        write_via_partial(target, _write_and_intrude(output), what="diff")
    assert output.read_bytes() == b"appeared meanwhile"
    kept = _kept_partial(output)
    assert kept.read_bytes() == b"the new content"
    assert f"the finished diff is kept as {kept}" in str(caught.value)


@pytest.mark.os_posix
@pytest.mark.skipif(sys.platform == "win32", reason="creating a symbolic link on Windows needs a privilege")
def test_a_dangling_link_at_the_output_is_refused_before_the_work_without_force(tmp_path: Path) -> None:
    # The final placement without force refuses any taken name; the check before the work agrees.
    output = tmp_path / "out.sdsnap"
    output.symlink_to(tmp_path / "missing")
    with pytest.raises(OutputExistsError, match="--force"):
        prepare_output(output, force=False)
    assert prepare_output(output, force=True).path == output


@pytest.mark.os_agnostic
@pytest.mark.parametrize("what", ["diff", "export"])
def test_a_failed_rename_with_force_keeps_the_finished_partial_and_names_it(tmp_path: Path, what: str) -> None:
    output = tmp_path / "out.sddiff"
    target = prepare_output(output, force=True)
    with pytest.raises(StoreAccessError, match="cannot put the") as caught:
        write_via_partial(target, _write_and_block(output), what=what)
    assert output.is_dir()
    kept = _kept_partial(output)
    assert kept.read_bytes() == b"the new content"
    assert f"the finished {what} is kept as {kept}" in str(caught.value)
    assert isinstance(caught.value.__cause__, OSError)


@pytest.mark.os_agnostic
def test_a_failure_before_the_content_is_complete_removes_the_partial(tmp_path: Path) -> None:
    output = tmp_path / "out.csv"

    def write(partial: Path) -> str:
        partial.write_bytes(b"half")
        raise OSError(errno.ENOSPC, "No space left on device")

    with pytest.raises(OSError, match="No space left"):
        write_via_partial(prepare_output(output, force=True), write, what="export")
    assert _names(tmp_path) == []


@pytest.mark.os_agnostic
def test_a_partial_that_vanished_before_the_rename_is_not_claimed_as_kept(tmp_path: Path) -> None:
    output = tmp_path / "out.csv"

    def write(partial: Path) -> str:
        partial.unlink()
        return "written"

    with pytest.raises(StoreAccessError, match="cannot put the export in place") as caught:
        write_via_partial(prepare_output(output, force=True), write, what="export")
    assert "kept" not in str(caught.value)
    assert _names(tmp_path) == []


def _interrupted_link(_source: object, _target: object) -> None:
    raise KeyboardInterrupt


@pytest.mark.os_posix
@pytest.mark.skipif(sys.platform == "win32", reason="Windows places through os.rename, never os.link")
def test_an_interrupt_during_the_placement_removes_the_partial(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Ctrl-C is not a failed rename: the run was stopped, and nothing of it stays behind.
    monkeypatch.setattr(os, "link", _interrupted_link)
    output = tmp_path / "out.csv"

    def write(partial: Path) -> str:
        partial.write_bytes(b"content")
        return "written"

    with pytest.raises(KeyboardInterrupt):
        write_via_partial(prepare_output(output, force=False), write, what="export")
    assert _names(tmp_path) == []


@pytest.mark.os_posix
def test_the_kept_partial_is_named_in_the_safe_text_form(tmp_path: Path) -> None:
    # An undecodable byte in the name reaches the message as its escape, as in every other notice.
    output = tmp_path / os.fsdecode(b"out\xff.sddiff")
    try:
        output.write_bytes(b"probe")
        output.unlink()
    except OSError as exc:
        pytest.skip(f"this filesystem refuses a name that is not valid UTF-8: {exc}")
    with pytest.raises(StoreAccessError) as caught:
        write_via_partial(prepare_output(output, force=True), _write_and_block(output), what="diff")
    kept = _kept_partial(output)
    message = str(caught.value)
    assert f"the finished diff is kept as {safe_text(str(kept))}" in message
    assert "out\\udcff.sddiff." in message
