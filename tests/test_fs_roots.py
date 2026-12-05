"""Root description, absolute paths and the system roots of ``sysdelta.adapters.fs.roots``."""

from __future__ import annotations

import platform
import re
import socket
import sys
from typing import TYPE_CHECKING

import pytest

from sysdelta.adapters.fs.roots import absolute_path, describe_root, host_facts, list_system_roots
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
