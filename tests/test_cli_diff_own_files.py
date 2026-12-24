"""Which rows ``diff`` counts as sysdelta's own, driven through the real ``snap`` and ``diff`` commands.

The output of the first snapshot lies inside the tree, so the second snapshot finds it there. It is
sysdelta's own by its exact name; a file of the user whose name only resembles it is not.
"""

from __future__ import annotations

import contextlib
import dataclasses
import functools
import os
import sqlite3
from typing import TYPE_CHECKING

import pytest
from fs_walk_helpers import (
    composed_name_finds_decomposed,
    decomposed_names_survive,
    make_case_sensitive,
    make_files,
    names_fold_case,
)

from sysdelta.adapters import cli as cli_mod
from sysdelta.adapters.fs.content import ContentReader
from sysdelta.adapters.fs.roots import describe_root, host_facts, is_inside_root
from sysdelta.adapters.fs.walker import make_walker
from sysdelta.adapters.registry.reading import open_registry
from sysdelta.adapters.store.snapshot import create_snapshot
from sysdelta.application.snapshot import SnapshotPorts, take_snapshot
from sysdelta.composition import build_testing

if TYPE_CHECKING:
    from collections.abc import Callable, Generator
    from pathlib import Path

    from click.testing import CliRunner

    from sysdelta.application.ports import ReportingWalkFiles
    from sysdelta.composition import AppServices

_NFC, _NFD = "caf" + chr(0xE9), "cafe" + chr(0x301)
_PARTIAL_TAIL = ".0123456789abcdef.partial"

_VARIANTS = [
    pytest.param("out.sdsnap", "OUT.sdsnap", id="case"),
    pytest.param(f"{_NFC}.sdsnap", f"{_NFD}.sdsnap", id="unicode-form"),
]


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    root = tmp_path / "tree"
    make_files(root, "keep.txt")
    return root


@pytest.fixture
def two_name_tree(tmp_path: Path) -> Path:
    """A tree that holds two files whose names differ in case or Unicode form; on Windows by the folder's own switch."""
    root = tmp_path / "tree"
    root.mkdir()
    if not make_case_sensitive(root) or not decomposed_names_survive(root) or composed_name_finds_decomposed(root):
        pytest.skip("this filesystem keeps names that differ in case or Unicode form as one file")
    make_files(root, "keep.txt")
    return root


def _snap(runner: CliRunner, output: Path, *args: str, obj: Callable[[], AppServices] = build_testing) -> None:
    result = runner.invoke(cli_mod.cli, ["snap", "-o", str(output), *args], obj=obj)
    assert result.exit_code == 0, result.output


def _rows(runner: CliRunner, before: Path, after: Path) -> dict[tuple[str, str], str]:
    """The category of every row of the diff, by root label and path.

    Without the noise rows: Windows moves the access time of a file that the first snapshot read.
    """
    output = after.with_suffix(".sddiff")
    result = runner.invoke(cli_mod.cli, ["diff", str(before), str(after), "-o", str(output)], obj=build_testing)
    assert result.exit_code == 0, result.output
    connection = sqlite3.connect(output)
    try:
        return {(root, path): category for root, path, category in connection.execute(_CATEGORIES)}
    finally:
        connection.close()


_CATEGORIES = "SELECT root, rel_path, category FROM changes WHERE NOT noise"


@pytest.mark.os_agnostic
@pytest.mark.parametrize(("given", "variant"), _VARIANTS)
def test_a_variant_of_the_output_s_name_created_by_the_user_is_added(
    cli_runner: CliRunner, two_name_tree: Path, tmp_path: Path, given: str, variant: str
) -> None:
    _snap(cli_runner, two_name_tree / given, "--path", f"t={two_name_tree}", "--ignore-case")
    (two_name_tree / variant).write_bytes(b"the user's\n")
    _snap(cli_runner, tmp_path / "after.sdsnap", "--path", f"t={two_name_tree}", "--ignore-case")

    rows = _rows(cli_runner, two_name_tree / given, tmp_path / "after.sdsnap")

    assert (rows["t", given], rows["t", variant]) == ("self", "added")


@pytest.mark.os_agnostic
@pytest.mark.parametrize(("given", "variant"), _VARIANTS)
def test_a_variant_of_the_output_s_name_deleted_by_the_user_is_deleted(
    cli_runner: CliRunner, two_name_tree: Path, tmp_path: Path, given: str, variant: str
) -> None:
    """The variant is in the first snapshot only and the output in the second only; they are no rename."""
    (two_name_tree / variant).write_bytes(b"the user's\n")
    _snap(cli_runner, two_name_tree / given, "--path", f"t={two_name_tree}", "--ignore-case")
    (two_name_tree / variant).unlink()
    _snap(cli_runner, tmp_path / "after.sdsnap", "--path", f"t={two_name_tree}", "--ignore-case")

    rows = _rows(cli_runner, two_name_tree / given, tmp_path / "after.sdsnap")

    assert {path: rows.get(("t", path)) for path in (given, variant)} == {given: "self", variant: "deleted"}


@pytest.mark.os_agnostic
def test_only_the_leftover_partial_of_the_exact_output_name_is_self(
    cli_runner: CliRunner, two_name_tree: Path, tmp_path: Path
) -> None:
    _snap(cli_runner, two_name_tree / "out.sdsnap", "--path", f"t={two_name_tree}", "--ignore-case")
    for name in ("out.sdsnap", "OUT.sdsnap"):
        (two_name_tree / f"{name}{_PARTIAL_TAIL}").write_bytes(b"half a store")
    _snap(cli_runner, tmp_path / "after.sdsnap", "--path", f"t={two_name_tree}", "--ignore-case")

    rows = _rows(cli_runner, two_name_tree / "out.sdsnap", tmp_path / "after.sdsnap")

    assert rows["t", f"out.sdsnap{_PARTIAL_TAIL}"] == "self"
    assert rows["t", f"OUT.sdsnap{_PARTIAL_TAIL}"] == "added"


@pytest.mark.os_posix
def test_the_output_is_self_when_the_second_snapshot_spells_the_root_another_way(
    cli_runner: CliRunner, tree: Path, tmp_path: Path
) -> None:
    link = tmp_path / "link"
    link.symlink_to(tree, target_is_directory=True)
    _snap(cli_runner, tree / "before.sdsnap", "--path", f"t={tree}")
    _snap(cli_runner, tmp_path / "after.sdsnap", "--path", f"t={link}")

    rows = _rows(cli_runner, tree / "before.sdsnap", tmp_path / "after.sdsnap")

    assert rows["t", "before.sdsnap"] == "self"


@pytest.mark.os_agnostic
def test_the_output_of_the_second_snapshot_is_self_too(cli_runner: CliRunner, tree: Path, tmp_path: Path) -> None:
    """The first snapshot holds the file that --force replaces; the second one leaves its own output out."""
    after = tree / "after.sdsnap"
    after.write_bytes(b"an earlier output\n")
    _snap(cli_runner, tmp_path / "before.sdsnap", "--path", f"t={tree}")
    _snap(cli_runner, after, "--path", f"t={tree}", "--force")

    rows = _rows(cli_runner, tmp_path / "before.sdsnap", after)

    assert rows["t", "after.sdsnap"] == "self"


@pytest.mark.os_agnostic
def test_the_output_is_self_in_every_root_that_holds_it(cli_runner: CliRunner, tree: Path, tmp_path: Path) -> None:
    make_files(tree, "sub/b.txt")
    before, roots = tree / "sub" / "before.sdsnap", ("--path", f"outer={tree}", "--path", f"inner={tree / 'sub'}")
    _snap(cli_runner, before, *roots)
    _snap(cli_runner, tmp_path / "after.sdsnap", *roots)

    rows = _rows(cli_runner, before, tmp_path / "after.sdsnap")

    assert (rows["outer", "sub/before.sdsnap"], rows["inner", "before.sdsnap"]) == ("self", "self")
    assert (rows["outer", "sub"], rows["inner", "."]) == ("self", "self")


def _services(walk_files: ReportingWalkFiles) -> AppServices:
    """The real commands, with *walk_files* walking the roots."""
    ports = SnapshotPorts(
        describe_root=describe_root,
        walk_files=walk_files,
        content_reader=ContentReader,
        create_snapshot=create_snapshot,
        host_facts=host_facts,
        is_inside_root=is_inside_root,
        open_registry=open_registry,
    )
    return dataclasses.replace(build_testing(), take_snapshot=functools.partial(take_snapshot, ports=ports))


def _walker_with_a_mount_at(foreign: Path) -> ReportingWalkFiles:
    """The walker, told that *foreign* is the root of another filesystem."""

    def device_of(path: str, result: os.stat_result) -> int:
        return result.st_dev + 1 if path == str(foreign) else result.st_dev

    return make_walker(device_of=device_of)


def _walker_not_listing(name: str) -> ReportingWalkFiles:
    """The walker, on a filesystem that finds a file as *name* and lists it under its other spelling only."""

    def list_directory(path: str, _identity: tuple[int, int]) -> Generator[os.DirEntry[str]]:
        with os.scandir(path) as entries:
            yield from (entry for entry in entries if entry.name != name)

    return make_walker(list_directory=list_directory)


@pytest.mark.os_agnostic
def test_an_output_that_replaced_a_file_spelled_in_another_case_is_self(
    cli_runner: CliRunner, tree: Path, tmp_path: Path
) -> None:
    """Whichever of the two spellings the disk keeps, both were recorded."""
    if not names_fold_case(tree):
        pytest.skip("this filesystem keeps names that differ in case as two files")
    (tree / "OUT.sdsnap").write_bytes(b"an earlier output\n")
    _snap(cli_runner, tree / "out.sdsnap", "--path", f"t={tree}", "--ignore-case", "--force")
    _snap(cli_runner, tmp_path / "after.sdsnap", "--path", f"t={tree}", "--ignore-case")

    rows = _rows(cli_runner, tree / "out.sdsnap", tmp_path / "after.sdsnap")

    listed = {entry.name for entry in tree.iterdir() if entry.name != "keep.txt"}
    assert {path: category for (_, path), category in rows.items() if path != "."} == dict.fromkeys(listed, "self")


@pytest.mark.os_agnostic
def test_a_file_created_beside_its_case_variant_in_a_folder_that_compares_case_is_added(
    cli_runner: CliRunner, two_name_tree: Path, tmp_path: Path
) -> None:
    """The root ignores case, this one folder does not: Windows allows that per folder."""
    make_files(two_name_tree, "a")
    _snap(cli_runner, tmp_path / "before.sdsnap", "--path", f"t={two_name_tree}", "--ignore-case")
    make_files(two_name_tree, "A")
    _snap(cli_runner, tmp_path / "after.sdsnap", "--path", f"t={two_name_tree}", "--ignore-case")

    rows = _rows(cli_runner, tmp_path / "before.sdsnap", tmp_path / "after.sdsnap")

    assert {path: category for (_, path), category in rows.items() if path != "."} == {"A": "added"}


@pytest.mark.os_agnostic
@pytest.mark.parametrize(("given", "listed"), _VARIANTS)
def test_an_output_the_disk_lists_under_another_spelling_is_self(
    cli_runner: CliRunner, two_name_tree: Path, tmp_path: Path, given: str, listed: str
) -> None:
    """HFS+ lists a composed name decomposed; another filesystem may keep the case of the file it replaced."""
    (two_name_tree / given).write_bytes(b"an earlier output\n")
    (two_name_tree / listed).hardlink_to(two_name_tree / given)
    services = _services(_walker_not_listing(given))
    args = ("--path", f"t={two_name_tree}", "--ignore-case")
    _snap(cli_runner, two_name_tree / given, *args, "--force", obj=lambda: services)
    (two_name_tree / given).replace(two_name_tree / listed)
    _snap(cli_runner, tmp_path / "after.sdsnap", *args)

    rows = _rows(cli_runner, two_name_tree / listed, tmp_path / "after.sdsnap")

    assert rows == {("t", "."): "self", ("t", listed): "self"}


@pytest.mark.os_agnostic
def test_an_output_on_a_mount_the_first_snapshot_did_not_enter_is_self(
    cli_runner: CliRunner, tree: Path, tmp_path: Path
) -> None:
    make_files(tree, "mnt/other.txt")
    before = tree / "mnt" / "before.sdsnap"
    services = _services(_walker_with_a_mount_at(tree / "mnt"))
    _snap(cli_runner, before, "--path", f"t={tree}", "--one-file-system", obj=lambda: services)
    _snap(cli_runner, tmp_path / "after.sdsnap", "--path", f"t={tree}")

    rows = _rows(cli_runner, before, tmp_path / "after.sdsnap")

    assert rows["t", "mnt/before.sdsnap"] == "self"
    assert rows["t", "mnt/other.txt"] == "added"
    assert rows["t", "mnt"] == "self"


@pytest.mark.os_posix
def test_an_output_in_a_folder_the_first_snapshot_could_not_list_is_self(
    cli_runner: CliRunner, tree: Path, tmp_path: Path
) -> None:
    make_files(tree, "locked/other.txt")
    locked = tree / "locked"
    locked.chmod(0o300)
    try:
        if os.access(locked, os.R_OK):
            pytest.skip("this user may read every folder")
        _snap(cli_runner, locked / "before.sdsnap", "--path", f"t={tree}")
    finally:
        locked.chmod(0o700)
    _snap(cli_runner, tmp_path / "after.sdsnap", "--path", f"t={tree}")

    rows = _rows(cli_runner, locked / "before.sdsnap", tmp_path / "after.sdsnap")

    assert (rows["t", "locked/before.sdsnap"], rows["t", "locked/other.txt"]) == ("self", "added")
    assert rows["t", "locked"] == "metadata"


@pytest.mark.os_agnostic
def test_a_hard_link_to_the_output_force_replaced_is_the_user_s(
    cli_runner: CliRunner, two_name_tree: Path, tmp_path: Path
) -> None:
    output, link = two_name_tree / "out.sdsnap", two_name_tree / "OUT.sdsnap"
    output.write_bytes(b"an earlier output\n")
    link.hardlink_to(output)
    _snap(cli_runner, output, "--path", f"t={two_name_tree}", "--ignore-case", "--force")
    _snap(cli_runner, tmp_path / "after.sdsnap", "--path", f"t={two_name_tree}", "--ignore-case")

    rows = _rows(cli_runner, output, tmp_path / "after.sdsnap")

    assert (rows["t", "out.sdsnap"], rows["t", "OUT.sdsnap"]) == ("self", "added")


@pytest.mark.os_linux
def test_the_output_and_its_leftover_in_a_folder_whose_name_is_not_text_are_self(
    cli_runner: CliRunner, tree: Path, tmp_path: Path
) -> None:
    folder = tree / os.fsdecode(b"d\xff")
    folder.mkdir()
    before = folder / "before.sdsnap"
    _snap(cli_runner, before, "--path", f"t={tree}")
    (folder / f"before.sdsnap{_PARTIAL_TAIL}").write_bytes(b"half a store")
    (folder / f"other.sdsnap{_PARTIAL_TAIL}").write_bytes(b"the user's\n")
    _snap(cli_runner, tmp_path / "after.sdsnap", "--path", f"t={tree}")

    rows = _rows(cli_runner, before, tmp_path / "after.sdsnap")

    assert rows["t", "d\\udcff/before.sdsnap"] == "self"
    assert rows["t", f"d\\udcff/before.sdsnap{_PARTIAL_TAIL}"] == "self"
    assert rows["t", f"d\\udcff/other.sdsnap{_PARTIAL_TAIL}"] == "added"
    assert rows["t", "d\\udcff"] == "self"


@pytest.mark.os_agnostic
def test_a_folder_renamed_in_case_is_shown_although_it_holds_the_output(
    cli_runner: CliRunner, two_name_tree: Path, tmp_path: Path
) -> None:
    """The rename is the user's; the output is only known under the folder's old name."""
    make_files(two_name_tree, "Out/keep.txt")
    _snap(cli_runner, two_name_tree / "Out" / "before.sdsnap", "--path", f"t={two_name_tree}", "--ignore-case")
    (two_name_tree / "Out").rename(two_name_tree / "OUT")
    _snap(cli_runner, tmp_path / "after.sdsnap", "--path", f"t={two_name_tree}", "--ignore-case")

    rows = _rows(cli_runner, two_name_tree / "OUT" / "before.sdsnap", tmp_path / "after.sdsnap")

    assert (rows["t", "OUT"], rows["t", "OUT/before.sdsnap"]) == ("metadata", "added")
    assert ("t", "Out") not in rows


@dataclasses.dataclass(frozen=True, slots=True, kw_only=True)
class _Unrecorded:
    """A first snapshot whose walk never saw its output's folder, and a second one that does.

    Attributes:
        folder: The output's folder below the tree.
        first: The first snapshot's arguments; ``{tree}`` stands for the tree.
        second: The second snapshot's arguments.
        found: The root label and the path under which the second snapshot finds the folder.
        mount: The folder that is another filesystem while the first snapshot runs.
        locked: The folder the first snapshot may enter and not list.
    """

    folder: str
    first: tuple[str, ...]
    second: tuple[str, ...]
    found: tuple[str, str]
    mount: str | None = None
    locked: str | None = None

    def row(self, name: str) -> tuple[str, str]:
        """The key of the row of *name* in the output's folder."""
        label, folder = self.found
        return label, name if folder == "." else f"{folder}/{name}"


_WHOLE_TREE = ("--path", "t={tree}")

_UNRECORDED = [
    pytest.param(
        _Unrecorded(
            folder="mnt/sub",
            first=(*_WHOLE_TREE, "--one-file-system"),
            second=_WHOLE_TREE,
            found=("t", "mnt/sub"),
            mount="mnt",
        ),
        id="below-a-mount",
    ),
    pytest.param(
        _Unrecorded(
            folder="locked/sub", first=_WHOLE_TREE, second=_WHOLE_TREE, found=("t", "locked/sub"), locked="locked"
        ),
        id="below-an-unlisted-folder",
        marks=pytest.mark.os_posix,
    ),
    pytest.param(
        _Unrecorded(
            folder="b",
            first=("--path", "a={tree}/a"),
            second=("--path", "a={tree}/a", "--path", "b={tree}/b"),
            found=("b", "."),
        ),
        id="outside-the-first-roots",
    ),
    pytest.param(
        _Unrecorded(folder="b", first=_WHOLE_TREE, second=("--path", "q={tree}"), found=("q", "b")),
        id="under-another-label",
    ),
    pytest.param(
        _Unrecorded(folder="b", first=(*_WHOLE_TREE, "--exclude", "b/"), second=_WHOLE_TREE, found=("t", "b")),
        id="excluded-from-the-first",
    ),
]


@contextlib.contextmanager
def _unlisted(folder: Path | None) -> Generator[None]:
    """Let nobody list *folder* inside the block; its entries can still be opened by name."""
    if folder is None:
        yield
        return
    folder.chmod(0o300)
    try:
        if os.access(folder, os.R_OK):
            pytest.skip("this user may read every folder")
        yield
    finally:
        folder.chmod(0o700)


def _first_snapshot(runner: CliRunner, tree: Path, case: _Unrecorded, name: str) -> Path:
    """Take the first snapshot of *case* into *name* in the output's folder."""
    make_files(tree, "a/one.txt", f"{case.folder}/keep.txt")
    output = tree / case.folder / name
    services = build_testing() if case.mount is None else _services(_walker_with_a_mount_at(tree / case.mount))
    with _unlisted(None if case.locked is None else tree / case.locked):
        _snap(runner, output, *_arguments(case.first, tree), obj=lambda: services)
    return output


def _arguments(arguments: tuple[str, ...], tree: Path) -> tuple[str, ...]:
    return ("--ignore-case", *(argument.replace("{tree}", str(tree)) for argument in arguments))


@pytest.mark.os_agnostic
@pytest.mark.parametrize("case", _UNRECORDED)
def test_an_output_in_a_folder_the_first_snapshot_did_not_record_is_self(
    cli_runner: CliRunner, tree: Path, tmp_path: Path, case: _Unrecorded
) -> None:
    """Its full path is the output path the first snapshot stored; what lies beside it is the user's."""
    before = _first_snapshot(cli_runner, tree, case, "out.sdsnap")
    (before.parent / f"out.sdsnap{_PARTIAL_TAIL}").write_bytes(b"half a store")
    _snap(cli_runner, tmp_path / "after.sdsnap", *_arguments(case.second, tree))

    rows = _rows(cli_runner, before, tmp_path / "after.sdsnap")

    names = ("out.sdsnap", f"out.sdsnap{_PARTIAL_TAIL}", "keep.txt")
    assert [rows[case.row(name)] for name in names] == ["self", "self", "added"]


@pytest.mark.os_agnostic
@pytest.mark.parametrize("names", [pytest.param(variant.values, id=variant.id) for variant in _VARIANTS])
@pytest.mark.parametrize("case", _UNRECORDED)
def test_a_variant_of_an_output_known_by_its_path_is_the_user_s(
    cli_runner: CliRunner, two_name_tree: Path, tmp_path: Path, case: _Unrecorded, names: tuple[str, str]
) -> None:
    given, variant = names
    (two_name_tree / case.folder).mkdir(parents=True)
    if not make_case_sensitive(two_name_tree / case.folder):
        pytest.skip("this folder keeps names that differ in case as one file")
    before = _first_snapshot(cli_runner, two_name_tree, case, given)
    for name in (variant, f"{variant}{_PARTIAL_TAIL}"):
        (before.parent / name).write_bytes(b"the user's\n")
    _snap(cli_runner, tmp_path / "after.sdsnap", *_arguments(case.second, two_name_tree))

    rows = _rows(cli_runner, before, tmp_path / "after.sdsnap")

    found = (given, variant, f"{variant}{_PARTIAL_TAIL}")
    assert [rows[case.row(name)] for name in found] == ["self", "added", "added"]


@pytest.mark.os_linux
def test_an_output_path_that_is_not_text_makes_no_file_self(cli_runner: CliRunner, tree: Path, tmp_path: Path) -> None:
    """The stored path spells the undecodable byte as an escape, which another folder can really be named."""
    raw, literal = tree / os.fsdecode(b"d\xff"), tree / "d\\udcff"
    for folder in (raw, literal):
        folder.mkdir()
    before = raw / "out.sdsnap"
    _snap(cli_runner, before, "--path", f"t={tree}", "--exclude", "d*/")
    (literal / "out.sdsnap").write_bytes(b"the user's\n")
    _snap(cli_runner, tmp_path / "after.sdsnap", "--path", f"q={tree}")

    rows = _rows(cli_runner, before, tmp_path / "after.sdsnap")

    assert rows["q", "d\\udcff/out.sdsnap"] == "added"
