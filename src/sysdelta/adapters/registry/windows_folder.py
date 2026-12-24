r"""The hive files of a Windows folder that is not running: a mounted disk or image.

Its hives get the labels a snapshot of the running Windows uses, so the two compare. A user's hive is
named after the user's SID there, which the SOFTWARE hive's list of profiles gives.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Final

from lib_registry import RegistryKeyError, open_hive

from ...domain.errors import RegistrySourceError
from ...domain.paths import printable
from ...domain.registry import data_text, join_key_path, registry_match_key
from .walk import READ_ERRORS

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping

    from lib_registry import HiveKey

_CONFIG: Final = ("Windows", "System32", "config")
#: The machine's hives below ``config`` and their labels; the first one lists the profiles.
_MACHINE_HIVES: Final = (
    ("SOFTWARE", "HKLM\\SOFTWARE"),
    ("SYSTEM", "HKLM\\SYSTEM"),
    ("SAM", "HKLM\\SAM"),
    ("SECURITY", "HKLM\\SECURITY"),
    ("DEFAULT", "HKU\\.DEFAULT"),
)
#: The folders that hold one folder per user.
_PROFILE_PARENTS: Final = (("Users",), ("Windows", "ServiceProfiles"))
_USER_CLASSES: Final = ("AppData", "Local", "Microsoft", "Windows", "UsrClass.dat")
_NOT_THERE: Final = "it is not there"
_PROFILE_LIST: Final = ("Microsoft", "Windows NT", "CurrentVersion", "ProfileList")


@dataclass(frozen=True, slots=True, kw_only=True)
class FoundHive:
    """A hive file a Windows folder should hold; without a ``path``, ``problem`` says why."""

    label: str
    path: Path | None = None
    problem: str = _NOT_THERE


class _UnusableError(Exception):
    """A file or folder that exists but is not read, with the reason."""


def _is_link(path: Path) -> bool:
    return path.is_symlink() or path.is_junction()


def _entry(folder: Path, name: str) -> Path | None:
    """Return the entry *name* of *folder*, found without regard to case where the exact name is missing.

    Raises:
        _UnusableError: The entry is a link, or *folder* cannot be read.
    """
    found: Path | None = folder / name
    try:
        if not os.path.lexists(folder / name):
            with os.scandir(folder) as entries:
                same = (entry.name for entry in entries if entry.name.casefold() == name.casefold())
                found = next((folder / other for other in same), None)
    except NotADirectoryError:
        return None
    except OSError as exc:
        msg = f"cannot read {printable(str(folder))}: {exc.strerror}"
        raise _UnusableError(msg) from exc
    if found is not None and _is_link(found):
        # The disk can come from another machine, where a link's target means nothing here or a file of this one.
        msg = f"{printable(str(found))} is a link, which is not followed"
        raise _UnusableError(msg)
    return found


def _below(folder: Path, names: tuple[str, ...]) -> Path | None:
    """Follow *names* down from *folder* without regard to case and without following a link."""
    current: Path | None = folder
    for name in names:
        if current is None:
            return None
        current = _entry(current, name)
    return current


def _hive(label: str, folder: Path, names: tuple[str, ...]) -> FoundHive:
    """Look for a hive file at *names* below *folder*."""
    try:
        path = _below(folder, names)
    except _UnusableError as exc:
        return FoundHive(label=label, problem=str(exc))
    if path is None:
        return FoundHive(label=label)
    if not path.is_file():
        return FoundHive(label=label, problem=f"{printable(str(path))} is not a file")
    return FoundHive(label=label, path=path)


def _profile_folders(root: Path, names: tuple[str, ...]) -> list[Path]:
    """Return the folder of every user below *names*, sorted.

    Links are left out: Windows makes some itself, such as ``All Users``, and none leads to a user's own folder.

    Raises:
        _UnusableError: The folder that holds them is a link or cannot be read.
    """
    parent = _below(root, names)
    if parent is None:
        return []
    try:
        folders = [folder for folder in parent.iterdir() if folder.is_dir() and not _is_link(folder)]
    except OSError as exc:
        msg = f"cannot read {printable(str(parent))}: {exc.strerror}"
        raise _UnusableError(msg) from exc
    # By name: Windows orders paths without regard to case, and the hives must come in one order everywhere.
    return sorted(folders, key=lambda folder: folder.name)


def _user_hives(root: Path, names: tuple[str, ...], sids: Mapping[str, str]) -> Iterator[FoundHive]:
    """Yield the hives of the users below *names*; a user without one, such as ``Public``, is none."""
    try:
        folders = _profile_folders(root, names)
    except _UnusableError as exc:
        yield FoundHive(label="HKU", problem=str(exc))
        return
    for folder in folders:
        user = join_key_path("HKU", sids.get(_folder_key(folder.parts), folder.name))
        for hive in (_hive(user, folder, ("NTUSER.DAT",)), _hive(f"{user}_Classes", folder, _USER_CLASSES)):
            if hive.path is not None or hive.problem != _NOT_THERE:
                yield hive


def _folder_key(parts: tuple[str, ...]) -> str:
    """Return what a profile folder is recognised by: its name and its parent's, without case."""
    return registry_match_key("\\".join(parts[-2:]))


def _profile_path(key: HiveKey) -> str | None:
    for value in key.values():
        if registry_match_key(value.name) == "PROFILEIMAGEPATH":
            return data_text(value.reg_type, value.data)
    return None


def _user_sids(software: Path | None) -> Mapping[str, str]:
    """Return the SID of each profile folder the SOFTWARE hive lists, by :func:`_folder_key`.

    A profile Windows set aside keeps its folder under a name ending in ``.bak``; the plain one wins.
    """
    sids: dict[str, str] = {}
    if software is None:
        return sids
    try:
        with open_hive(software, on_damage=lambda _error: None) as hive:
            key = hive.root
            for name in _PROFILE_LIST:
                key = key.open_subkey(name)
            for subkey in key.subkeys():
                sid = subkey.name
                try:
                    path = _profile_path(key.open_subkey(sid))
                except RegistryKeyError:
                    continue
                if path is None:
                    continue
                folder = _folder_key(tuple(path.split("\\")))
                if folder not in sids or sids[folder].casefold().endswith(".bak"):
                    sids[folder] = sid
    except READ_ERRORS:
        # The hives are read all the same, named after their folders.
        return sids
    return sids


def find_hives(windows_root: str) -> tuple[FoundHive, ...]:
    r"""Find the hive files of the Windows installation in *windows_root*.

    Args:
        windows_root: The folder that holds the ``Windows`` folder, such as the mount point of its drive.

    Returns:
        The machine's hives, then those of each user that has one; without a path where one is missing
        or not read. A user no profile list names is labelled after the folder.

    Raises:
        RegistrySourceError: There is no ``Windows\System32\config`` in *windows_root*.
    """
    root = Path(windows_root)
    try:
        config = _below(root, _CONFIG)
    except _UnusableError as exc:
        msg = f"no Windows installation in {printable(windows_root)}: {exc}"
        raise RegistrySourceError(msg) from exc
    if config is None:
        msg = f"no Windows installation in {printable(windows_root)}: it has no Windows/System32/config folder"
        raise RegistrySourceError(msg)
    found = [_hive(label, config, (name,)) for name, label in _MACHINE_HIVES]
    sids = _user_sids(found[0].path)
    for names in _PROFILE_PARENTS:
        found.extend(_user_hives(root, names, sids))
    return tuple(found)


__all__ = ["FoundHive", "find_hives"]
