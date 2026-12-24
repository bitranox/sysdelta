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
_PROFILE_LIST: Final = ("Microsoft", "Windows NT", "CurrentVersion", "ProfileList")


@dataclass(frozen=True, slots=True, kw_only=True)
class FoundHive:
    """A hive file a Windows folder should hold; ``path`` is None when it is not there."""

    label: str
    path: Path | None


def _entry(folder: Path, name: str) -> Path | None:
    """Return the entry *name* of *folder*, found without regard to case where the exact name is missing."""
    exact = folder / name
    if exact.exists():
        return exact
    try:
        with os.scandir(folder) as entries:
            return next((folder / entry.name for entry in entries if entry.name.casefold() == name.casefold()), None)
    except OSError:
        return None


def _below(folder: Path, names: tuple[str, ...]) -> Path | None:
    """Follow *names* down from *folder* without regard to case."""
    current: Path | None = folder
    for name in names:
        if current is None:
            return None
        current = _entry(current, name)
    return current


def _profile_folders(root: Path) -> Iterator[Path]:
    """Yield the folder of every user, sorted; links such as ``All Users`` lead to a folder listed elsewhere."""
    for names in _PROFILE_PARENTS:
        parent = _below(root, names)
        if parent is None:
            continue
        try:
            folders = sorted(parent.iterdir())
        except OSError:
            continue
        yield from (folder for folder in folders if not folder.is_symlink() and not folder.is_junction())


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
        The machine's hives, a missing one without a path, then those of each user that has one. A
        user no profile list names is labelled after the folder.

    Raises:
        RegistrySourceError: There is no ``Windows\System32\config`` in *windows_root*.
    """
    root = Path(windows_root)
    config = _below(root, _CONFIG)
    if config is None:
        msg = f"no Windows installation in {windows_root}: it has no Windows/System32/config folder"
        raise RegistrySourceError(msg)
    found = [FoundHive(label=label, path=_entry(config, name)) for name, label in _MACHINE_HIVES]
    sids = _user_sids(found[0].path)
    for folder in _profile_folders(root):
        user = join_key_path("HKU", sids.get(_folder_key(folder.parts), folder.name))
        for label, names in ((user, ("NTUSER.DAT",)), (f"{user}_Classes", _USER_CLASSES)):
            path = _below(folder, names)
            if path is not None:
                found.append(FoundHive(label=label, path=path))
    return tuple(found)


__all__ = ["FoundHive", "find_hives"]
