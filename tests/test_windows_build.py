"""The settings the Windows program is built with, and the icon and licence texts it carries.

The build itself needs a Windows host with a C compiler and takes minutes, so it is no test. These
tests hold what it reads: a setting that points at nothing, or a version that was left behind,
would only show in a finished release.
"""

from __future__ import annotations

import re
import struct
import zlib
from pathlib import Path
from typing import NamedTuple

import pytest
from make_icon import ICON_PATH, SIZES, build_icon
from packaging.markers import Marker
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


class _Requirement(BaseModel):
    name: str
    marker: str | None = None
    extra: list[str] = []


class _Locked(BaseModel):
    name: str
    dependencies: list[_Requirement] = []
    optional_dependencies: dict[str, list[_Requirement]] = Field(default={}, alias="optional-dependencies")


class _Lock(BaseModel):
    package: list[_Locked]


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


def _modules_on_windows() -> set[str]:
    """The packages the locked project needs at run time on 64-bit Windows."""
    lock = _Lock.model_validate(read_toml(PROJECT_ROOT / "uv.lock"))
    packages = {package.name: package for package in lock.package}
    assert len(packages) == len(lock.package), "uv.lock lists a package twice; this walk would miss one of them"
    windows = {
        "extra": "",
        "implementation_name": "cpython",
        "os_name": "nt",
        "platform_machine": "AMD64",
        "platform_python_implementation": "CPython",
        "platform_system": "Windows",
        "python_full_version": "3.15.0",
        "python_version": "3.15",
        "sys_platform": "win32",
    }
    needed: set[str] = set()
    waiting = [_Requirement(name="sysdelta")]
    while waiting:
        requirement = waiting.pop()
        package = packages[requirement.name]
        found = package.dependencies + [
            entry for extra in requirement.extra for entry in package.optional_dependencies[extra]
        ]
        for entry in found:
            if entry.name not in needed and (entry.marker is None or Marker(entry.marker).evaluate(windows)):
                needed.add(entry.name)
                waiting.append(entry)
    return needed


def _licence_sections() -> dict[str, str]:
    """The committed licence texts by the name in their heading."""
    text = (PROJECT_ROOT / "assets" / "THIRD-PARTY-LICENSES.txt").read_text(encoding="utf-8")
    parts = re.split(r"^={80}\n(.+)\n={80}\n", text, flags=re.MULTILINE)
    names = parts[1::2]
    assert len(set(names)) == len(names), "a heading stands twice"
    return dict(zip(names, parts[2::2], strict=True))


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    ("source", "target"),
    [("LICENSE", "LICENSE.txt"), ("assets/THIRD-PARTY-LICENSES.txt", "THIRD-PARTY-LICENSES.txt")],
)
def test_the_build_carries_the_licence_texts(pyproject: _Pyproject, source: str, target: str) -> None:
    assert f"--include-data-files={source}={target}" in pyproject.tool.bmk.nuitka.nuitka_args
    assert (PROJECT_ROOT / source).is_file()


@pytest.mark.os_agnostic
def test_every_part_of_the_windows_program_has_its_licence_text() -> None:
    needed = _modules_on_windows() | {"Python", "Nuitka runtime"}
    assert "colorama" in needed, "the walk through uv.lock no longer follows the Windows markers"

    assert set(_licence_sections()) == needed, "run: python assets/make_licenses.py"


@pytest.mark.os_agnostic
def test_no_licence_text_is_empty() -> None:
    sections = _licence_sections()

    # The shortest licence among them, a two-clause BSD or MIT text, is about 1000 characters.
    assert [name for name, text in sections.items() if len(text.strip()) < 500] == []


@pytest.mark.os_agnostic
@pytest.mark.parametrize("part", ["OpenSSL", "bzip2", "libffi", "expat", "Zstandard", "mimalloc"])
def test_the_python_section_covers_the_libraries_inside_python(part: str) -> None:
    assert part in _licence_sections()["Python"]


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
