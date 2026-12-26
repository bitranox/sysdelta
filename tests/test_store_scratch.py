"""The private file a run without ``-o`` uses: where it lies, who may read it, and what is removed when."""

from __future__ import annotations

import logging
import os
import stat
import subprocess
import time
from typing import TYPE_CHECKING

import pytest
from scratch_env import cache_environ, cache_folder

from sysdelta.adapters.store.connection import create_partial
from sysdelta.adapters.store.scratch import cache_base, scratch_output
from sysdelta.composition import build_testing
from sysdelta.domain.errors import StoreAccessError

if TYPE_CHECKING:
    from io import BufferedReader
    from pathlib import Path

HOUR = 3600
DAY = 24 * HOUR
NOW = 1_800_000_000.0
LEFT = "procmon-0123456789abcdef.sdproc"
LEFT_PARTIAL = f"{LEFT}.fedcba9876543210.partial"


@pytest.fixture
def home(tmp_path: Path) -> Path:
    path = tmp_path / "home"
    path.mkdir()
    return path


def _leave(home: Path, name: str, *, age: float) -> Path:
    """A file of *name* in the cache folder, last written *age* seconds before NOW."""
    folder = cache_folder(home)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    path.write_bytes(b"left")
    os.utime(path, (NOW - age, NOW - age))
    return path


def _enter_and_leave(home: Path, *, now: float = NOW) -> None:
    with scratch_output(environ=cache_environ(home), now=lambda: now):
        pass


# --- where ---


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    ("platform", "environ", "expected"),
    [
        ("win32", {"LOCALAPPDATA": "C:\\Users\\u\\AppData\\Local", "HOME": "C:\\x"}, "C:\\Users\\u\\AppData\\Local"),
        ("darwin", {"HOME": "/Users/u", "XDG_CACHE_HOME": "/elsewhere"}, "/Users/u/Library/Caches"),
        ("linux", {"HOME": "/opt/u", "XDG_CACHE_HOME": "/elsewhere"}, "/elsewhere"),
        ("linux", {"HOME": "/opt/u"}, "/opt/u/.cache"),
        ("linux", {"HOME": "/opt/u", "XDG_CACHE_HOME": ""}, "/opt/u/.cache"),
        ("linux", {"HOME": "/opt/u", "XDG_CACHE_HOME": "relative"}, "/opt/u/.cache"),
        ("freebsd15", {"HOME": "/opt/u"}, "/opt/u/.cache"),
    ],
)
def test_the_cache_folder_of_each_platform(platform: str, environ: dict[str, str], expected: str) -> None:
    assert str(cache_base(environ, platform)) == expected


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    ("platform", "environ", "named"),
    [
        ("win32", {}, "LOCALAPPDATA"),
        ("win32", {"LOCALAPPDATA": "Local"}, "LOCALAPPDATA"),
        ("win32", {"LOCALAPPDATA": "C:Local"}, "LOCALAPPDATA"),
        ("darwin", {"HOME": ""}, "HOME"),
        ("linux", {}, "HOME"),
        ("linux", {"HOME": "u"}, "HOME"),
    ],
)
def test_without_a_cache_folder_the_way_out_is_named(platform: str, environ: dict[str, str], named: str) -> None:
    """No other folder is tried: the temp folder is shared with every user."""
    with pytest.raises(StoreAccessError) as refused:
        cache_base(environ, platform)

    assert named in str(refused.value)
    assert "-o FILE" in str(refused.value)


@pytest.mark.os_agnostic
def test_the_file_does_not_exist_yet_and_each_run_has_its_own(home: Path) -> None:
    environ = cache_environ(home)
    with scratch_output(environ=environ) as first, scratch_output(environ=environ) as second:
        assert first.parent == second.parent == cache_folder(home)
        assert first != second
        assert not first.exists()


@pytest.mark.os_agnostic
def test_the_testing_services_stay_out_of_the_cache_folder(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for name, value in cache_environ(home).items():
        monkeypatch.setenv(name, value)

    with build_testing().scratch_output() as path:
        path.write_bytes(b"x")
        assert path.is_absolute()
        assert not path.is_relative_to(home)

    assert not path.parent.exists()
    assert list(home.iterdir()) == []


# --- who may read ---


@pytest.mark.os_posix
@pytest.mark.parametrize("mode", [None, 0o755, 0o777, 0o500])
def test_the_folder_is_the_users_alone(home: Path, mode: int | None) -> None:
    """One that is there already, made by hand or by an older release, is closed to others."""
    folder = cache_folder(home)
    if mode is not None:
        folder.mkdir(parents=True)
        folder.chmod(mode)

    with scratch_output(environ=cache_environ(home)):
        assert stat.S_IMODE(folder.stat().st_mode) == 0o700


@pytest.mark.os_windows
@pytest.mark.parametrize("exists", [False, True])
def test_the_folder_is_the_users_alone_on_windows(home: Path, *, exists: bool) -> None:
    subprocess.run(  # noqa: S603 - a path this test made
        ["icacls", str(home), "/grant", "*S-1-1-0:(OI)(CI)(RX)"],  # noqa: S607 - a Windows tool
        capture_output=True,
        check=True,
    )
    folder = cache_folder(home)
    if exists:
        folder.mkdir()

    with scratch_output(environ=cache_environ(home)) as path:
        path.write_bytes(b"x")
        rights = [_sddl(folder), _sddl(path)]

    assert "D:P" in rights[0]
    assert not [text for text in rights if ";;;WD)" in text]


def _sddl(path: Path) -> str:
    done = subprocess.run(  # noqa: S603 - a path this test made
        ["powershell", "-NoProfile", "-Command", f"(Get-Acl -LiteralPath '{path}').Sddl"],  # noqa: S607
        capture_output=True,
        check=True,
        encoding="oem",
        errors="replace",
    )
    return done.stdout.strip()


@pytest.mark.os_posix
def test_a_cache_folder_that_is_a_link_is_refused(home: Path, tmp_path: Path) -> None:
    """Behind it lies a folder that is not sysdelta's: neither its rights nor its files are touched."""
    target = tmp_path / "shared"
    target.mkdir()
    target.chmod(0o755)
    old = target / LEFT
    old.write_bytes(b"left")
    os.utime(old, (NOW - 2 * DAY, NOW - 2 * DAY))
    folder = cache_folder(home)
    folder.parent.mkdir(parents=True, exist_ok=True)
    folder.symlink_to(target)

    with pytest.raises(StoreAccessError, match="is a link") as refused:
        _enter_and_leave(home)

    assert "-o FILE" in str(refused.value)
    assert old.read_bytes() == b"left"
    assert stat.S_IMODE(target.stat().st_mode) == 0o755


@pytest.mark.os_windows
def test_a_cache_folder_that_is_a_junction_is_refused(home: Path, tmp_path: Path) -> None:
    target = tmp_path / "shared"
    target.mkdir()
    old = target / LEFT
    old.write_bytes(b"left")
    os.utime(old, (NOW - 2 * DAY, NOW - 2 * DAY))
    subprocess.run(  # noqa: S603 - paths this test made
        ["cmd", "/c", "mklink", "/J", str(cache_folder(home)), str(target)],  # noqa: S607 - a Windows tool
        capture_output=True,
        check=True,
    )

    with pytest.raises(StoreAccessError, match="is a link"):
        _enter_and_leave(home)

    assert old.read_bytes() == b"left"


@pytest.mark.os_agnostic
def test_a_file_in_the_place_of_the_folder_is_refused_and_kept(home: Path) -> None:
    folder = cache_folder(home)
    folder.parent.mkdir(parents=True, exist_ok=True)
    folder.write_bytes(b"mine")

    with pytest.raises(StoreAccessError, match="-o FILE"):
        _enter_and_leave(home)

    assert folder.read_bytes() == b"mine"


# --- what is removed at the end ---


@pytest.mark.os_agnostic
@pytest.mark.parametrize("failure", [None, ValueError, KeyboardInterrupt])
def test_nothing_stays_however_the_run_ends(home: Path, failure: type[BaseException] | None) -> None:
    def run() -> None:
        with scratch_output(environ=cache_environ(home)) as path:
            path.write_bytes(b"result")
            create_partial(path).write_bytes(b"half a result")
            if failure is not None:
                raise failure

    if failure is None:
        run()
    else:
        with pytest.raises(failure):
            run()

    assert list(cache_folder(home).iterdir()) == []


@pytest.mark.os_agnostic
def test_only_the_files_of_the_run_are_removed_at_the_end(home: Path) -> None:
    with scratch_output(environ=cache_environ(home)) as path:
        path.write_bytes(b"result")
        beside = [path.with_name(name) for name in (LEFT, LEFT_PARTIAL, f"{path.name}.txt", f"{path.name}.partial")]
        for other in beside:
            other.write_bytes(b"other")

    assert sorted(cache_folder(home).iterdir()) == sorted(beside)


@pytest.mark.os_posix
@pytest.mark.skipif(getattr(os, "geteuid", lambda: 1)() == 0, reason="root may delete from a read-only folder")
def test_a_result_that_cannot_be_deleted_is_reported(home: Path, caplog: pytest.LogCaptureFixture) -> None:
    """It holds command lines, so the user must learn that it is still there, and where."""
    folder = cache_folder(home)

    def run(failure: Exception | None) -> Path:
        with scratch_output(environ=cache_environ(home)) as path:
            path.write_bytes(b"result")
            folder.chmod(0o500)
            left.append(path)
            if failure is not None:
                raise failure
        return path

    left: list[Path] = []
    with pytest.raises(StoreAccessError, match="can hold passwords") as reported:
        run(None)
    assert str(left[0]) in str(reported.value)

    with caplog.at_level(logging.WARNING), pytest.raises(ValueError, match="the first failure"):
        run(ValueError("the first failure"))
    assert left[1].name in caplog.text
    folder.chmod(0o700)


@pytest.mark.os_windows
def test_a_result_another_program_holds_is_reported(home: Path) -> None:
    def run() -> None:
        with scratch_output(environ=cache_environ(home)) as path:
            path.write_bytes(b"result")
            held.append(path.open("rb"))

    held: list[BufferedReader] = []
    try:
        with pytest.raises(StoreAccessError, match="can hold passwords"):
            run()
    finally:
        for handle in held:
            handle.close()


# --- leftovers of killed runs ---


@pytest.mark.os_agnostic
@pytest.mark.parametrize("name", [LEFT, LEFT_PARTIAL])
@pytest.mark.parametrize(("age", "stays"), [(2 * DAY, False), (DAY + 1, False), (DAY, True), (HOUR, True)])
def test_a_leftover_goes_when_it_is_older_than_a_day(home: Path, name: str, age: float, *, stays: bool) -> None:
    left = _leave(home, name, age=age)

    _enter_and_leave(home)

    assert left.exists() is stays


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    "name",
    [
        "notes.txt",
        "result.sdproc",
        "procmon-.sdproc",
        "procmon-0123456789abcde.sdproc",
        "procmon-0123456789abcdef0.sdproc",
        "procmon-0123456789ABCDEF.sdproc",
        "my-procmon-0123456789abcdef.sdproc",
        "procmon-0123456789abcdef.sdproc.bak",
        "procmon-0123456789abcdef.sdproc.partial",
        "procmon-0123456789abcdef.sdproc.0123.partial",
        "procmon-0123456789abcdef.sddiff",
    ],
)
def test_any_other_file_stays_however_old(home: Path, name: str) -> None:
    other = _leave(home, name, age=400 * DAY)

    _enter_and_leave(home)

    assert other.read_bytes() == b"left"


@pytest.mark.os_posix
def test_a_link_stays_and_so_does_what_it_leads_to(home: Path, tmp_path: Path) -> None:
    target = tmp_path / "target"
    target.write_bytes(b"mine")
    folder = cache_folder(home)
    folder.mkdir(parents=True)
    link = folder / LEFT
    link.symlink_to(target)
    for path in (link, target):
        os.utime(path, (NOW - 2 * DAY, NOW - 2 * DAY), follow_symlinks=False)

    _enter_and_leave(home)

    assert link.is_symlink()
    assert target.read_bytes() == b"mine"


@pytest.mark.os_agnostic
def test_a_folder_with_the_name_of_a_leftover_stays(home: Path) -> None:
    folder = cache_folder(home) / LEFT
    folder.mkdir(parents=True)
    (folder / "inside").write_bytes(b"mine")
    os.utime(folder, (NOW - 2 * DAY, NOW - 2 * DAY))

    _enter_and_leave(home)

    assert (folder / "inside").read_bytes() == b"mine"


@pytest.mark.os_agnostic
@pytest.mark.parametrize("now", [NOW - 400 * DAY, 0.0, NOW - 3 * DAY])
def test_a_file_from_the_future_stays(home: Path, now: float) -> None:
    """The clock was or is wrong: how old the file is cannot be told, and another run may be using it."""
    left = _leave(home, LEFT, age=2 * DAY)

    _enter_and_leave(home, now=now)

    assert left.exists()


@pytest.mark.os_agnostic
def test_the_real_clock_is_used_when_none_is_given(home: Path) -> None:
    ages = {LEFT: 2 * DAY, LEFT_PARTIAL: HOUR}
    old, young = (_leave(home, name, age=NOW - time.time() + age) for name, age in ages.items())

    with scratch_output(environ=cache_environ(home)):
        assert (old.exists(), young.exists()) == (False, True)


@pytest.mark.os_windows
def test_a_leftover_that_cannot_be_removed_is_no_error(home: Path) -> None:
    left = _leave(home, LEFT, age=2 * DAY)

    with left.open("rb"):
        _enter_and_leave(home)

    assert left.exists()
