"""Root description, absolute paths and the system roots of ``sysdelta.adapters.fs.roots``."""

from __future__ import annotations

import os
import platform
import re
import socket
import sys
from typing import TYPE_CHECKING

import pytest

from sysdelta.adapters.fs.roots import (
    _longest_mount_type,  # pyright: ignore[reportPrivateUsage]
    absolute_path,
    describe_root,
    host_facts,
    is_inside_root,
    list_system_roots,
)
from sysdelta.domain.enums import Capability, SourceKind
from sysdelta.domain.paths import default_label

if TYPE_CHECKING:
    from pathlib import Path

    from sysdelta.application.ports import DescribeRoot, ListSystemRoots
    from sysdelta.domain.records import RootInfo

    # Static conformance: the adapters satisfy the ports they implement.
    _assert_describe_root: DescribeRoot = describe_root
    _assert_list_system_roots: ListSystemRoots = list_system_roots


def _describe(path: Path, *, label: str | None = None, ignore_case: bool | None = None) -> RootInfo:
    return describe_root(str(path), label=label, source_kind=SourceKind.PATH, ignore_case=ignore_case)


@pytest.mark.os_agnostic
def test_a_root_without_a_label_gets_its_normalised_path(tmp_path: Path) -> None:
    info = _describe(tmp_path)
    expected = default_label(absolute_path(str(tmp_path)), case_insensitive=info.case_insensitive)
    assert info.label == expected
    assert info.os_path == absolute_path(str(tmp_path))
    assert info.source_kind is SourceKind.PATH


@pytest.mark.os_agnostic
def test_absolute_path_collapses_dot_segments(tmp_path: Path) -> None:
    assert absolute_path(str(tmp_path / "a" / ".." / "b")) == str(tmp_path / "b")


@pytest.mark.os_posix
def test_absolute_path_does_not_follow_a_symlink(tmp_path: Path) -> None:
    (tmp_path / "x" / "real").mkdir(parents=True)
    (tmp_path / "link").symlink_to(tmp_path / "x" / "real", target_is_directory=True)
    assert absolute_path(str(tmp_path / "link" / ".." / "b")) == str(tmp_path / "b")


@pytest.mark.os_agnostic
def test_ignore_case_overrides_the_platform_default(tmp_path: Path) -> None:
    assert _describe(tmp_path, ignore_case=True).case_insensitive is True
    assert _describe(tmp_path, ignore_case=False).case_insensitive is False


@pytest.mark.os_agnostic
def test_an_explicit_label_is_kept(tmp_path: Path) -> None:
    assert _describe(tmp_path, label="data").label == "data"


@pytest.mark.os_posix
def test_posix_roots_can_see_mode_owner_and_ctime(tmp_path: Path) -> None:
    capabilities = _describe(tmp_path).capabilities
    assert {Capability.MODE, Capability.OWNER, Capability.CTIME, Capability.FILE_ID, Capability.NLINK} <= capabilities
    assert Capability.WIN_ATTRIBUTES not in capabilities


@pytest.mark.os_windows
def test_windows_roots_can_see_attributes_but_not_mode(tmp_path: Path) -> None:
    capabilities = _describe(tmp_path).capabilities
    assert {Capability.WIN_ATTRIBUTES, Capability.FILE_ID, Capability.NLINK} <= capabilities
    assert not {Capability.MODE, Capability.OWNER, Capability.CTIME} & capabilities


@pytest.mark.os_agnostic
def test_no_root_claims_signatures(tmp_path: Path) -> None:
    assert Capability.SIGNATURE not in _describe(tmp_path).capabilities


@pytest.mark.os_agnostic
def test_birth_time_follows_what_the_root_stat_offers(tmp_path: Path) -> None:
    offered = hasattr(tmp_path.stat(), "st_birthtime_ns")
    assert (Capability.BIRTH_TIME in _describe(tmp_path).capabilities) is offered


@pytest.mark.os_linux
def test_linux_reports_a_filesystem_type(tmp_path: Path) -> None:
    fs_type = _describe(tmp_path).fs_type
    assert isinstance(fs_type, str)
    assert fs_type


# Two mountinfo lines with the same mount point: the second is mounted over the first and is
# the filesystem a path there actually reaches.
_STACKED_MOUNTS = (
    "1 0 0:1 / / rw - ext4 /dev/a rw",
    "2 1 0:2 / /data rw - ext4 /dev/b rw",
    "3 2 0:3 / /data rw - cgroup2 cg rw",
)


@pytest.mark.os_agnostic
@pytest.mark.parametrize("os_path", ["/data", "/data/x"])
def test_a_stacked_mount_point_reports_the_type_mounted_last(os_path: str) -> None:
    assert _longest_mount_type(_STACKED_MOUNTS, os_path) == "cgroup2"


@pytest.mark.os_agnostic
def test_a_longer_mount_point_wins_over_a_shorter_one_listed_after_it() -> None:
    table = (
        "1 0 0:1 / / rw - ext4 /dev/a rw",
        "2 1 0:2 / /data/x rw - tmpfs tmpfs rw",
        "3 1 0:3 / /data rw - cgroup2 cg rw",
    )

    assert _longest_mount_type(table, "/data/x/y") == "tmpfs"
    assert _longest_mount_type(table, "/data/z") == "cgroup2"


@pytest.mark.os_linux
def test_linux_roots_can_see_acls(tmp_path: Path) -> None:
    assert Capability.ACL in _describe(tmp_path).capabilities


@pytest.mark.os_posix
def test_the_posix_system_root_is_slash() -> None:
    assert list_system_roots() == ["/"]


@pytest.mark.os_windows
def test_windows_system_roots_are_drive_roots() -> None:
    roots = list_system_roots()
    assert roots
    assert all(re.fullmatch(r"[A-Z]:\\", root) for root in roots)
    assert roots == sorted(roots)


@pytest.mark.os_agnostic
def test_host_facts_name_the_host_platform_and_release() -> None:
    assert host_facts() == (socket.gethostname(), sys.platform, platform.platform())


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    ("root", "output", "inside"),
    [
        ("tree", "treehouse/x.sdsnap", False),
        ("tree", "tree/x.sdsnap", True),
        ("tree", "tree/sub/x.sdsnap", True),
        ("tree", "x.sdsnap", False),
    ],
)
def test_output_inside_root_is_judged_on_path_components(tmp_path: Path, root: str, output: str, inside: bool) -> None:
    (tmp_path / "tree").mkdir()

    info = describe_root(str(tmp_path / root), label=None, source_kind=SourceKind.PATH, ignore_case=None)

    assert is_inside_root(str(tmp_path / output), info) is inside


@pytest.mark.os_agnostic
def test_every_path_is_inside_a_filesystem_root(tmp_path: Path) -> None:
    anchor = os.path.splitdrive(str(tmp_path))[0] + os.sep
    info = describe_root(anchor, label=None, source_kind=SourceKind.PATH, ignore_case=None)

    assert is_inside_root(str(tmp_path / "x.sdsnap"), info)


@pytest.mark.os_posix
def test_an_output_reached_through_a_symlink_is_inside_the_root_it_resolves_into(tmp_path: Path) -> None:
    # Creating a symlink on Windows needs a privilege a test cannot assume.
    real = tmp_path / "real"
    real.mkdir()
    (tmp_path / "link").symlink_to(real, target_is_directory=True)
    (real / "away").symlink_to(tmp_path, target_is_directory=True)
    info = describe_root(str(real), label=None, source_kind=SourceKind.PATH, ignore_case=None)

    assert is_inside_root(str(tmp_path / "link" / "out.sdsnap"), info)
    assert not is_inside_root(str(real / "away" / "out.sdsnap"), info)


@pytest.mark.os_linux
def test_a_root_given_through_a_symlink_reports_the_filesystem_of_its_target(tmp_path: Path) -> None:
    # /proc is a proc mount on every Linux; the link to it lies on the temporary directory's
    # filesystem, which is never proc. The stored root path stays the link as given.
    link = tmp_path / "link"
    link.symlink_to("/proc", target_is_directory=True)

    info = _describe(link)

    assert info.fs_type == "proc"
    assert info.os_path == str(link)
