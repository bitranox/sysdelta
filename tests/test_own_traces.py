"""Which registry values Windows writes because sysdelta ran."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from sysdelta.adapters.cli.running_programs import running_programs
from sysdelta.domain.own_traces import is_own_trace
from sysdelta.domain.registry import RegistryValueRecord

KEY = "ControlSet001\\Services\\bam\\State\\UserSettings\\S-1-5-21-1-2-3-1001"
NAME = "\\Device\\HarddiskVolume3\\Tools\\python.exe"
PROGRAMS = ("C:\\Tools\\python.exe",)


def _value(name: str = NAME, *, reg_type: int = 3, size: int = 24) -> RegistryValueRecord:
    return RegistryValueRecord(key_no=0, name=name, reg_type=reg_type, size=size, data=None, data_hash=b"")


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    ("name", "key_path"),
    [
        (NAME, KEY),
        (NAME.upper(), KEY.upper()),
        (NAME.replace("Volume3", "Volume12"), KEY.replace("001\\", "002\\")),
    ],
)
def test_the_last_run_time_of_an_own_program_is_a_trace(name: str, key_path: str) -> None:
    assert is_own_trace(_value(name), key_path=key_path, programs=("D:\\x.exe", *PROGRAMS))


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    ("name", "key_path"),
    [
        ("\\Device\\HarddiskVolume3\\Tools\\pythonw.exe", KEY),
        ("\\Device\\HarddiskVolume3\\Other\\Tools\\python.exe", KEY),
        ("\\Device\\HarddiskVolume3x\\Tools\\python.exe", KEY),
        ("\\Tools\\python.exe", KEY),
        ("SequenceNumber", KEY),
        (NAME, KEY + "\\Below"),
        (NAME, "X" + KEY),
        (NAME, "ControlSet001\\Services\\Vendor"),
    ],
)
def test_another_program_name_or_key_is_not_a_trace(name: str, key_path: str) -> None:
    assert not is_own_trace(_value(name), key_path=key_path, programs=PROGRAMS)


@pytest.mark.os_agnostic
@pytest.mark.parametrize(("reg_type", "size"), [(1, 24), (3, 23), (3, 25), (3, 0)])
def test_a_value_unlike_the_one_windows_writes_is_not_a_trace(reg_type: int, size: int) -> None:
    assert not is_own_trace(_value(reg_type=reg_type, size=size), key_path=KEY, programs=PROGRAMS)


@pytest.mark.os_agnostic
def test_a_deleted_value_is_a_change_someone_else_made() -> None:
    assert not is_own_trace(None, key_path=KEY, programs=PROGRAMS)


@pytest.mark.os_windows
@pytest.mark.skipif(sys.platform != "win32", reason="only Windows notes which programs ran")
def test_the_running_programs_are_named_by_their_real_paths() -> None:
    programs = running_programs()
    assert os.path.realpath(sys.executable) in programs
    assert all(Path(path).is_absolute() and os.path.realpath(path) == path for path in programs)


@pytest.mark.os_agnostic
@pytest.mark.skipif(sys.platform == "win32", reason="Windows notes which programs ran")
def test_elsewhere_no_program_is_named() -> None:
    assert running_programs() == ()
