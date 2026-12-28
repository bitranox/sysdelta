"""Collect ``THIRD-PARTY-LICENSES.txt``: the licence texts of everything in the Windows program.

The Windows zip holds Python, parts of Nuitka and every package sysdelta needs, and most of their
licences ask that the text travels with the program. The build takes the committed file
(``[tool.bmk.nuitka]`` in ``pyproject.toml``); run ``python assets/make_licenses.py`` after the
dependencies changed. It needs uv and the internet.

The packages come from ``uv.lock``, but their texts from the Windows wheels, not from the
environment this runs in: colorama is only installed on Windows. No version is written into the
file, because the lock moves with every dependency update while the texts hardly ever change.

Nothing that is downloaded is run: the packages are wheels checked against the hashes in
``uv.lock``, and Nuitka, which is published as source only, is read from its archive, because
installing it would run its build script.
"""

from __future__ import annotations

import hashlib
import io
import json
import platform
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
import zipfile
from email.parser import HeaderParser
from pathlib import Path

__all__ = ["LICENSES_PATH", "main"]

PROJECT_ROOT = Path(__file__).resolve().parent.parent
LICENSES_PATH = Path(__file__).resolve().with_name("THIRD-PARTY-LICENSES.txt")

_HEADER = """\
The Windows program of sysdelta contains Python, parts of the Nuitka compiler and the Python
packages below. sysdelta's own licence is in LICENSE.txt. Each part stays under its own licence,
whose text follows as its authors publish it.

"""
_LICENCE_NAMES = ("licen", "copying", "notice", "authors")
_INCORPORATED = "Licenses and Acknowledgements for Incorporated Software\n"
# What Nuitka compiles into a program built as a folder; its other copies are build tools.
_NUITKA_COPIES = ("zlib", "libbacktrace")


def _uv(*arguments: str) -> str:
    """Run uv in the project and return what it printed."""
    return subprocess.run(  # noqa: S603 - fixed argv: uv with arguments from this module
        ["uv", *arguments],  # noqa: S607 - uv has no fixed place; the developer's PATH names it
        cwd=PROJECT_ROOT,
        check=True,
        capture_output=True,
        encoding="utf-8",
        timeout=300,
    ).stdout


def _download(url: str) -> bytes:
    """Fetch one file from the Python project or from PyPI."""
    with urllib.request.urlopen(url, timeout=60) as response:  # noqa: S310 - only the https addresses below
        return response.read()


def _install(target: Path, *arguments: str) -> None:
    """Unpack the Windows wheels of some packages into ``target``."""
    windows = ("--python-platform", "windows", "--python-version", "3.15", "--only-binary", ":all:")
    _uv("pip", "install", "--no-config", "--no-deps", *windows, "--target", str(target), *arguments)


def _joined(texts: list[str]) -> str:
    """Join licence texts, each once and with LF line ends."""
    return "\n\n".join(dict.fromkeys(text.replace("\r\n", "\n").strip() for text in texts))


def _package_sections(folder: Path) -> dict[str, str]:
    """The licence texts of the packages in ``uv.lock``, by the package's name there."""
    requirements = folder / "requirements.txt"
    # An export leaves the development tools out: they are an extra, and none is asked for.
    requirements.write_text(
        _uv("export", "--quiet", "--locked", "--no-emit-project", "--format", "requirements-txt"), encoding="utf-8"
    )
    wheels = folder / "wheels"
    _install(wheels, "--require-hashes", "--requirement", str(requirements))
    sections: dict[str, str] = {}
    for info in wheels.glob("*.dist-info"):
        name = HeaderParser().parsestr((info / "METADATA").read_text(encoding="utf-8"))["Name"]
        files = sorted(
            path
            for path in info.rglob("*")
            if path.is_file() and any(word in path.name.lower() for word in _LICENCE_NAMES)
        )
        if not files:
            message = f"{name} ships no licence file; add its text by hand"
            raise SystemExit(message)
        sections[name.lower().replace("_", "-").replace(".", "-")] = _joined(
            [path.read_text(encoding="utf-8") for path in files]
        )
    return sections


def _nuitka_section() -> str:
    """The licence of the C code Nuitka compiles into every program, from its newest release."""
    release = json.loads(_download("https://pypi.org/pypi/nuitka/json"))
    (source,) = [file for file in release["urls"] if file["packagetype"] == "sdist"]
    archive = _download(source["url"])
    if hashlib.sha256(archive).hexdigest() != source["digests"]["sha256"]:
        message = "the Nuitka archive does not have the checksum PyPI names"
        raise SystemExit(message)
    copies = [f"nuitka/build/inline_copy/{name}/LICENSE" for name in _NUITKA_COPIES]
    texts: list[str] = []
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as package:
        top = package.getnames()[0].split("/")[0]
        for name in ["NOTICE.txt", "LICENSE-RUNTIME.txt", *copies]:
            member = package.extractfile(f"{top}/{name}")
            if member is None:
                message = f"{name} in the Nuitka archive is no file"
                raise SystemExit(message)
            texts.append(member.read().decode("utf-8"))
    return _joined(texts)


def _python_section() -> str:
    """The licence of Python for Windows and of the libraries inside it.

    The file in the Windows package names OpenSSL, bzip2, libffi and Zstandard; the licence page
    of the documentation names what is compiled into Python itself, such as expat and mimalloc.
    """
    version = platform.python_version()
    archive = _download(f"https://www.python.org/ftp/python/{version}/python-{version}-embed-amd64.zip")
    with zipfile.ZipFile(io.BytesIO(archive)) as package:
        shipped = package.read("LICENSE.txt").decode("utf-8").replace("\r\n", "\n")
    page = _download(f"https://raw.githubusercontent.com/python/cpython/v{version}/Doc/license.rst").decode("utf-8")
    _, title, incorporated = page.partition(_INCORPORATED)
    if not title:
        message = "Python's licence page no longer has the section on incorporated software"
        raise SystemExit(message)
    return f"{shipped.strip()}\n\n{title}{incorporated.strip()}"


def main() -> None:
    """Write the file anew."""
    with tempfile.TemporaryDirectory() as name:
        packages = _package_sections(Path(name))
    sections = {"Python": _python_section(), "Nuitka runtime": _nuitka_section()}
    sections |= dict(sorted(packages.items()))
    rule = "=" * 80
    body = "\n\n".join(f"{rule}\n{title}\n{rule}\n\n{text}\n" for title, text in sections.items())
    LICENSES_PATH.write_text(_HEADER + body, encoding="utf-8", newline="\n")
    sys.stdout.write(f"{LICENSES_PATH.name}: {len(sections)} parts\n")


if __name__ == "__main__":
    main()
