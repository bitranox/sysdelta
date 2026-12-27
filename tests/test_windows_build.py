"""The settings the Windows program is built with, and the icon it carries.

The build itself needs a Windows host with a C compiler and takes minutes, so it is no test. These
tests hold what it reads: a setting that points at nothing, or a version that was left behind,
would only show in a finished release.
"""

from __future__ import annotations

import struct
import zlib
from pathlib import Path
from typing import NamedTuple

import pytest
from make_icon import ICON_PATH, SIZES, build_icon
from pydantic import BaseModel, Field
from toml_files import read_toml

PROJECT_ROOT = Path(__file__).resolve().parent.parent


class _Project(BaseModel):
    version: str


class _NuitkaTable(BaseModel):
    targets: list[str]
    form: str
    nuitka_args: list[str] = Field(alias="nuitka-args")


class _BmkTable(BaseModel):
    nuitka: _NuitkaTable


class _ToolTable(BaseModel):
    bmk: _BmkTable


class _Pyproject(BaseModel):
    project: _Project
    tool: _ToolTable

    def argument(self, flag: str) -> str:
        """The value of one Nuitka flag that must be given exactly once."""
        values = [
            arg.partition("=")[2] for arg in self.tool.bmk.nuitka.nuitka_args if arg.partition("=")[0] == f"--{flag}"
        ]
        assert len(values) == 1, f"--{flag} is given {len(values)} times"
        return values[0]


class _Image(NamedTuple):
    size: int
    pixels: bytes


@pytest.fixture(scope="module")
def pyproject() -> _Pyproject:
    return _Pyproject.model_validate(read_toml(PROJECT_ROOT / "pyproject.toml"))


def _images(icon: bytes) -> list[_Image]:
    """The pictures in an icon file. PNG data is unpacked: how zlib packs it differs by platform."""
    reserved, kind, count = struct.unpack_from("<HHH", icon)
    assert (reserved, kind) == (0, 1), "not an icon file"
    images: list[_Image] = []
    for index in range(count):
        width, height, _, _, _, bits, length, offset = struct.unpack_from("<BBBBHHII", icon, 6 + 16 * index)
        assert width == height
        assert bits == 32
        data = icon[offset : offset + length]
        assert len(data) == length, "the directory points past the end of the file"
        if data.startswith(b"\x89PNG"):
            start = data.index(b"IDAT")
            packed = int.from_bytes(data[start - 4 : start], "big")
            data = zlib.decompress(data[start + 4 : start + 4 + packed])
        images.append(_Image(width or 256, data))
    return images


@pytest.mark.os_agnostic
def test_the_program_is_built_for_windows_as_a_folder(pyproject: _Pyproject) -> None:
    assert pyproject.tool.bmk.nuitka.targets == ["windows-x86_64"]
    assert pyproject.tool.bmk.nuitka.form == "folder"


@pytest.mark.os_agnostic
@pytest.mark.parametrize("flag", ["product-version", "file-version"])
def test_the_program_names_the_version_of_the_project(pyproject: _Pyproject, flag: str) -> None:
    assert pyproject.argument(flag) == pyproject.project.version, (
        f"set --{flag} in [tool.bmk.nuitka] to the project's version"
    )


@pytest.mark.os_agnostic
def test_the_build_takes_the_committed_icon(pyproject: _Pyproject) -> None:
    assert PROJECT_ROOT / pyproject.argument("windows-icon-from-ico") == ICON_PATH
    assert ICON_PATH.is_file()


@pytest.mark.os_agnostic
def test_the_committed_icon_is_what_the_script_draws() -> None:
    committed = _images(ICON_PATH.read_bytes())

    assert [image.size for image in committed] == list(SIZES)
    # Named by size: pytest would take minutes to show how two large pictures differ.
    drawn = _images(build_icon())
    outdated = [image.size for image, fresh in zip(committed, drawn, strict=True) if image != fresh]
    assert outdated == [], "run: python assets/make_icon.py"
