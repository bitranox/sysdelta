"""Executable type detection from a file's first bytes."""

from __future__ import annotations

import pytest

from sysdelta.domain.enums import ExeType
from sysdelta.domain.exetype import EXE_HEAD_BYTES, FAT_ARCH_MAX, detect_exe_type


@pytest.mark.os_agnostic
def test_pinned_constants() -> None:
    assert (EXE_HEAD_BYTES, FAT_ARCH_MAX) == (8, 30)


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    ("head", "expected"),
    [
        (b"MZ\x90\x00\x03\x00\x00\x00", ExeType.PE),
        (b"\x7fELF\x02\x01\x01\x00", ExeType.ELF),
        (bytes.fromhex("feedface") + b"\x00" * 4, ExeType.MACHO),
        (bytes.fromhex("feedfacf") + b"\x00" * 4, ExeType.MACHO),
        (bytes.fromhex("cefaedfe") + b"\x00" * 4, ExeType.MACHO),
        (bytes.fromhex("cffaedfe") + b"\x00" * 4, ExeType.MACHO),
        (bytes.fromhex("cafebabe00000002"), ExeType.MACHO),
        (bytes.fromhex("cafebabf00000001"), ExeType.MACHO),
        (bytes.fromhex("cafebabe0000001e"), ExeType.MACHO),
        (b"#!/bin/sh", ExeType.SCRIPT),
    ],
)
def test_detects_each_type(head: bytes, expected: ExeType) -> None:
    assert detect_exe_type(head) is expected


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    "head",
    [
        bytes.fromhex("cafebabe00000034"),  # Java class file, major version 52
        bytes.fromhex("cafebabe0000001f"),  # one past the fat architecture limit
        bytes.fromhex("cafebabe00000000"),  # zero architectures
        bytes.fromhex("cafebabe000000"),  # too short to hold the count
        b"",
        b"M",
        b"#",
        b"\x7fEL",
        b"hello world",
    ],
)
def test_returns_none_for_non_executables(head: bytes) -> None:
    assert detect_exe_type(head) is None
