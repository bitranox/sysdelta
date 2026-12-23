"""Shared helpers of the walker tests: describe a ``tmp_path`` root and walk it."""

from __future__ import annotations

import os
import subprocess
import sys
from typing import TYPE_CHECKING, Final

import pytest

from sysdelta.adapters.fs.roots import describe_root
from sysdelta.adapters.fs.walker import walk_files
from sysdelta.application.models import WalkPlan
from sysdelta.domain.enums import SourceKind

if TYPE_CHECKING:
    from pathlib import Path

    from sysdelta.application.models import WalkedEntry
    from sysdelta.application.ports import ReportingWalkFiles
    from sysdelta.domain.records import FileRecord, OwnEntry, RootInfo


def ignore_boundary(_path: str) -> None:
    """Drop a reported filesystem boundary; the tests that count them pass their own callback."""


def ignore_self_path(_skip_path: str, _seen_as: str) -> None:
    """Drop a reported spelling of a skip path; the tests that check them pass their own callback."""


def ignore_own_entry(_entry: OwnEntry) -> None:
    """Drop a reported own entry; the tests that check them pass their own callback."""


def root_of(path: Path, *, ignore_case: bool | None = None) -> RootInfo:
    """Describe *path* as a PATH root."""
    return describe_root(str(path), label=None, source_kind=SourceKind.PATH, ignore_case=ignore_case)


def walk_items(
    path: Path,
    *,
    plan: WalkPlan | None = None,
    walker: ReportingWalkFiles = walk_files,
    ignore_case: bool | None = None,
) -> list[WalkedEntry]:
    """Walk *path* and return every entry in order."""
    return list(
        walker(
            root_of(path, ignore_case=ignore_case),
            plan=plan or WalkPlan(),
            on_boundary=ignore_boundary,
            on_self_path=ignore_self_path,
        )
    )


def own_entries(
    root: RootInfo, *skip_paths: Path, walker: ReportingWalkFiles = walk_files, one_file_system: bool = False
) -> list[OwnEntry]:
    """Walk *root* with the output and partial file *skip_paths* and return the own entries it reports, each once."""
    found: list[OwnEntry] = []
    plan = WalkPlan(skip_paths=tuple(str(path) for path in skip_paths), one_file_system=one_file_system)
    for _ in walker(root, plan=plan, on_own_entry=found.append):
        pass
    return list(dict.fromkeys(found))


def walk_records(
    path: Path,
    *,
    plan: WalkPlan | None = None,
    walker: ReportingWalkFiles = walk_files,
    ignore_case: bool | None = None,
) -> dict[str, FileRecord]:
    """Walk *path* and return the records keyed by ``rel_path``."""
    items = walk_items(path, plan=plan, walker=walker, ignore_case=ignore_case)
    return {item.record.rel_path: item.record for item in items}


#: 2300-01-01T00:00:00Z in seconds: in nanoseconds it does not fit a signed 64-bit integer.
YEAR_2300_SECONDS: Final = 10_413_792_000
#: The largest value a signed 64-bit integer holds.
INT64_MAX: Final = 2**63 - 1
#: 2300-01-01T00:00:00Z in nanoseconds.
YEAR_2300_NS: Final = YEAR_2300_SECONDS * 1_000_000_000
#: 2400-06-01T00:00:00Z in nanoseconds: also beyond the signed 64-bit range, and later.
YEAR_2400_NS: Final = 13_582_598_400 * 1_000_000_000


def set_far_future_times(path: Path) -> None:
    """Move *path*'s access and modification times to the year 2300, or skip the test.

    A filesystem that cannot store such a time keeps a smaller one; then the case under test
    does not exist there.
    """
    os.utime(path, (YEAR_2300_SECONDS, YEAR_2300_SECONDS))
    if path.stat().st_mtime_ns <= INT64_MAX:
        pytest.skip("this filesystem cannot store a time beyond the signed 64-bit nanosecond range")


def set_far_future_mtime_ns(path: Path, mtime_ns: int) -> None:
    """Set *path*'s access and modification times to *mtime_ns* exactly, or skip the test.

    A filesystem that cannot store the time exactly keeps another one; then the case under test
    does not exist there.
    """
    os.utime(path, ns=(mtime_ns, mtime_ns))
    if path.stat().st_mtime_ns != mtime_ns:
        pytest.skip("this filesystem cannot store this time beyond the signed 64-bit nanosecond range")


def make_files(base: Path, *rel_paths: str) -> None:
    """Create each ``/``-separated relative path as a small file, with its parents."""
    for rel in rel_paths:
        target = base.joinpath(*rel.split("/"))
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("x", encoding="utf-8")


def make_junction(link: Path, target: Path) -> None:
    """Create a Windows directory junction (what ``mklink /J`` makes) at *link* pointing at *target*."""
    if sys.platform != "win32":
        pytest.fail("a junction exists on Windows only")
    # Imported here: _winapi exists on Windows only.
    import _winapi

    _winapi.CreateJunction(str(target), str(link))


def make_case_sensitive(folder: Path) -> bool:
    """Try to turn on NTFS's per-folder case sensitivity for the empty *folder*; whether names in it now differ by case.

    On Windows this runs ``fsutil file setCaseSensitiveInfo``, seen to work there on an empty folder.
    The answer comes from trying two names in the folder, not from the command, so a refusal reads as
    False. On every other system the filesystem decides.
    """
    if sys.platform == "win32":
        subprocess.run(
            [r"C:\Windows\System32\fsutil.exe", "file", "setCaseSensitiveInfo", ".", "enable"],
            cwd=folder,
            capture_output=True,
            check=False,
            timeout=30,
        )
    return not names_fold_case(folder)


def decomposed_names_survive(directory: Path) -> bool:
    """Whether *directory* lists a decomposed (NFD) file name as it was created.

    A filesystem that normalises names (HFS+ lists NFD for everything, a ZFS dataset with
    ``normalization`` set) cannot hold a composed and a decomposed spelling apart, so a test of
    one listed in place of the other has no case to test there.
    """
    probe = directory / ("probe" + chr(0x301))
    probe.write_text("x", encoding="utf-8")
    try:
        return probe.name in {entry.name for entry in directory.iterdir()}
    finally:
        probe.unlink()


def names_fold_case(directory: Path) -> bool:
    """Whether *directory* finds a file under a name that differs from its own only in case.

    NTFS and a default APFS volume do: there two names that differ only in case are one file,
    so a test that needs them to be two files has no case to test there, and a test that needs
    them to be one file has none on a filesystem that compares case.
    """
    probe = directory / "probe-Case"
    probe.write_text("x", encoding="utf-8")
    try:
        return (directory / "PROBE-CASE").exists()
    finally:
        probe.unlink()


def composed_name_finds_decomposed(directory: Path) -> bool:
    """Whether the composed (NFC) spelling of a name finds a file created decomposed (NFD).

    APFS and HFS+ do, so there the two spellings name one file; ext4, NTFS and a ZFS dataset
    without ``normalization`` keep them as two files.
    """
    probe = directory / ("probe" + chr(0x301))
    probe.write_text("x", encoding="utf-8")
    try:
        return (directory / ("prob" + chr(0xE9))).exists()
    finally:
        probe.unlink()


__all__ = [
    "INT64_MAX",
    "YEAR_2300_NS",
    "YEAR_2300_SECONDS",
    "YEAR_2400_NS",
    "composed_name_finds_decomposed",
    "decomposed_names_survive",
    "ignore_boundary",
    "ignore_own_entry",
    "ignore_self_path",
    "make_case_sensitive",
    "make_files",
    "make_junction",
    "names_fold_case",
    "own_entries",
    "root_of",
    "set_far_future_mtime_ns",
    "set_far_future_times",
    "walk_items",
    "walk_records",
]
