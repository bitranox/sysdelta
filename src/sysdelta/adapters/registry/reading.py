r"""Opening the registry a snapshot asks for, one root per hive.

A root is one hive under the name the running Windows shows it by (``HKLM\SOFTWARE``, ``HKU\<SID>``), so a
snapshot of the running registry compares with one of the same hives as files.
"""

from __future__ import annotations

import sys
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

from lib_registry import RegistryKeyError, open_hive, open_raw_key

from ...application.models import Notice
from ...domain.enums import NoticeCode, SourceKind
from ...domain.errors import RegistrySourceError
from ...domain.paths import printable
from ...domain.records import RootInfo
from ...domain.registry import join_key_path
from .protected import PROTECTED_HIVES, saved_protected_hives
from .walk import READ_ERRORS, RegistryWalk
from .windows_folder import find_hives

if TYPE_CHECKING:
    from collections.abc import Callable, Generator, Iterator, Mapping
    from contextlib import AbstractContextManager
    from pathlib import Path

    from lib_registry import RegistryHiveDamagedError

    from ...application.models import HiveRequest, RegistryRequest
    from ...domain.registry import RegistryItem
    from .walk import ReadableKey

_MACHINE: Final = "HKLM"
_USERS: Final = "HKU"
_LINK_TYPE: Final = 6
_EXAMPLES: Final = 3
_PROTECTED_LABELS: Final = frozenset(f"{_MACHINE}\\{name}" for name in PROTECTED_HIVES)


@dataclass(frozen=True, slots=True, kw_only=True)
class _LiveRoot:
    """A root of the running registry."""

    info: RootInfo
    open_start: Callable[[], ReadableKey]
    with_subkeys: bool


@dataclass(frozen=True, slots=True, kw_only=True)
class _HiveRoot:
    """A root that is a hive file."""

    info: RootInfo


class _Damage:
    """The damaged records of one hive: how many, the first few, and the first one not yet taken."""

    def __init__(self) -> None:
        self.count = 0
        self.examples: list[str] = []
        self._untaken: RegistryHiveDamagedError | None = None

    def note(self, error: RegistryHiveDamagedError) -> None:
        self.count += 1
        if len(self.examples) < _EXAMPLES:
            self.examples.append(printable(str(error)))
        self._untaken = self._untaken or error

    def take(self) -> RegistryHiveDamagedError | None:
        error, self._untaken = self._untaken, None
        return error


class _Reading:
    """The open registry of one request (:class:`~sysdelta.application.ports.RegistryReading`)."""

    def __init__(self, *, keep_data_max_bytes: int) -> None:
        self._keep = keep_data_max_bytes
        self._sources: dict[str, _LiveRoot | _HiveRoot] = {}
        self._notices: list[Notice] = []

    @property
    def roots(self) -> tuple[RootInfo, ...]:
        return tuple(source.info for source in self._sources.values())

    @property
    def notices(self) -> tuple[Notice, ...]:
        protected = [label for label in self._sources if label in _PROTECTED_LABELS and self._is_file(label)]
        if not protected:
            return tuple(self._notices)
        message = f"the snapshot holds {' and '.join(protected)}, account password hashes included: keep it private"
        return (*self._notices, Notice(code=NoticeCode.PROTECTED_HIVES, message=message))

    def _is_file(self, label: str) -> bool:
        return isinstance(self._sources[label], _HiveRoot)

    def warn(self, code: NoticeCode, message: str) -> None:
        self._notices.append(Notice(code=code, message=message))

    def add_live(self, label: str, open_start: Callable[[], ReadableKey], *, with_subkeys: bool = True) -> None:
        info = _root_info(label, label, SourceKind.REGISTRY)
        self._sources[label] = _LiveRoot(info=info, open_start=open_start, with_subkeys=with_subkeys)

    def add_hive(self, label: str, path: str) -> None:
        """Add a hive file after opening it once, so that a file that is no hive is known before the walk.

        Raises:
            OSError: The file cannot be read.
            RegistryHiveError: It is not a hive.
        """
        if label in self._sources:
            msg = f"two hives have the name {label}"
            raise RegistrySourceError(msg)
        with open_hive(path, on_damage=lambda _error: None) as hive:
            if hive.needs_recovery:
                message = (
                    f"{label}: the last write to {printable(path)} did not finish, so its newest changes can be missing"
                )
                self.warn(NoticeCode.HIVE_NOT_RECOVERED, message)
        self._sources[label] = _HiveRoot(info=_root_info(label, path, SourceKind.HIVE))

    def walk(self, root: RootInfo) -> Iterator[RegistryItem]:
        source = self._sources[root.label]
        if isinstance(source, _LiveRoot):
            walk = RegistryWalk(keep_data_max_bytes=self._keep, with_subkeys=source.with_subkeys, names_first=True)
            return walk.items(source.open_start)
        return self._walk_hive(source.info)

    def _walk_hive(self, root: RootInfo) -> Iterator[RegistryItem]:
        damage = _Damage()
        walk = RegistryWalk(keep_data_max_bytes=self._keep, take_damage=damage.take)
        try:
            hive = open_hive(root.os_path, on_damage=damage.note)
        except READ_ERRORS as exc:
            error = exc

            def refuse() -> ReadableKey:
                raise error

            yield from walk.items(refuse)
            return
        with hive:
            yield from walk.items(lambda: hive.root)
        if damage.count:
            examples = "; ".join(damage.examples)
            self.warn(NoticeCode.HIVE_DAMAGED, f"{root.label}: left out {damage.count} damaged records: {examples}")


def _root_info(label: str, os_path: str, kind: SourceKind) -> RootInfo:
    return RootInfo(
        label=label, source_kind=kind, os_path=os_path, fs_type=None, case_insensitive=True, capabilities=frozenset()
    )


def _is_link(parent: ReadableKey, name: str) -> bool:
    """Tell whether the subkey *name* only points at another key; one that cannot be read is taken for a key."""
    try:
        key = parent.open_subkey(name)
    except RegistryKeyError:
        return False
    try:
        return any(value.reg_type == _LINK_TYPE and value.name == "SymbolicLinkValue" for value in key.values())
    except RegistryKeyError:
        return False
    finally:
        key.close()


def _add_live_roots(reading: _Reading, open_key: Callable[[str], ReadableKey], copies: Mapping[str, Path]) -> None:
    """Add the hives of the running Windows; those saved to *copies* are read from there."""

    def start(top: str, name: str) -> Callable[[], ReadableKey]:
        def open_start() -> ReadableKey:
            parent = open_key(top)
            try:
                return parent.open_subkey(name)
            finally:
                parent.close()

        return open_start

    reading.add_live(_MACHINE, lambda: open_key(_MACHINE), with_subkeys=False)
    for top in (_MACHINE, _USERS):
        parent = open_key(top)
        try:
            names = [subkey.name for subkey in parent.subkeys()]
            for name in names:
                if _is_link(parent, name):
                    continue
                # A hive file carries no name of its own case, so the machine's hives are labelled in upper case.
                label = join_key_path(top, name.upper() if top == _MACHINE else name)
                copy = copies.get(name.upper()) if top == _MACHINE else None
                if copy is None:
                    reading.add_live(label, start(top, name))
                else:
                    reading.add_hive(label, str(copy))
        finally:
            parent.close()


def _add_named_hive(reading: _Reading, hive: HiveRequest) -> None:
    """Add a hive file the user named; ``RegistrySourceError`` when it cannot be read."""
    try:
        reading.add_hive(hive.label, hive.path)
    except READ_ERRORS as exc:
        msg = f"cannot read the hive {printable(hive.path)}: {exc}"
        raise RegistrySourceError(msg) from exc


def _add_windows_root(reading: _Reading, windows_root: str) -> None:
    """Add every hive of a Windows folder; one that is missing or unreadable is a warning.

    Raises:
        RegistrySourceError: No hive of the folder can be read.
    """
    before = len(reading.roots)
    missing: list[str] = []
    broken: list[str] = []
    for hive in find_hives(windows_root):
        if hive.path is None:
            missing.append(f"{hive.label}: no hive read: {hive.problem}")
            reading.warn(NoticeCode.HIVE_MISSING, missing[-1])
            continue
        try:
            reading.add_hive(hive.label, str(hive.path))
        except (*READ_ERRORS, RegistrySourceError) as exc:
            broken.append(f"{hive.label}: cannot read {printable(str(hive.path))}: {exc}")
            reading.warn(NoticeCode.HIVE_MISSING, broken[-1])
    if len(reading.roots) == before:
        # The warnings go with the refusal, and a hive that is there but broken says more than one that is not there.
        reasons = "; ".join((broken or missing)[:_EXAMPLES])
        msg = f"no hive could be read in {printable(windows_root)}: {reasons}"
        raise RegistrySourceError(msg)


@contextmanager
def open_registry(
    request: RegistryRequest,
    *,
    open_live_key: Callable[[str], ReadableKey] | None = None,
    save_protected: Callable[[], AbstractContextManager[Mapping[str, Path]]] = saved_protected_hives,
) -> Generator[_Reading]:
    """Open the registry *request* names.

    Args:
        request: What to read.
        open_live_key: Opens a top key of the running registry; None takes the real one.
        save_protected: Saves the protected hives for the time of the reading.

    Yields:
        The roots, their walks and the warnings.

    Raises:
        RegistrySourceError: This is not Windows, a named hive file cannot be read, a Windows folder
            holds no Windows or no readable hive, or the protected hives cannot be saved.
    """
    reading = _Reading(keep_data_max_bytes=request.keep_data_max_bytes)
    if not request.live:
        for hive in request.hives:
            _add_named_hive(reading, hive)
        if request.windows_root is not None:
            _add_windows_root(reading, request.windows_root)
        yield reading
        return
    if open_live_key is None and sys.platform != "win32":
        msg = "only Windows has a running registry; read its files with --hive or --windows-root"
        raise RegistrySourceError(msg)
    saved: AbstractContextManager[Mapping[str, Path]] = save_protected() if request.protected_hives else nullcontext({})
    with saved as copies:
        _add_live_roots(reading, open_live_key or open_raw_key, copies)
        yield reading


__all__ = ["open_registry"]
