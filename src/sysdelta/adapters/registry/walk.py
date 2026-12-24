"""The walk over a registry key and everything below it, the same for a live key and one of a hive file."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from functools import partial
from typing import TYPE_CHECKING, Final, Protocol

from lib_registry import RegistryHiveError, RegistryKeyError

from ...domain.registry import (
    RegistryKeyFailure,
    RegistryKeyRecord,
    RegistryValueRecord,
    join_key_path,
    safe_name,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from lib_registry import KeyInfo, RawSubkey, RawValue

    from ...domain.registry import RegistryItem

#: What reading one key can raise; the walk notes it at the key and goes on.
READ_ERRORS: Final = (RegistryKeyError, RegistryHiveError, OSError)


class ReadableKey(Protocol):
    """An open key as ``lib_registry`` gives it, of the live registry or of a hive file."""

    def info(self) -> KeyInfo: ...

    def subkeys(self) -> Iterator[RawSubkey]: ...

    def values(self) -> Iterator[RawValue]: ...

    def open_subkey(self, name: str, /) -> ReadableKey: ...

    def close(self) -> None: ...


@dataclass(slots=True, kw_only=True)
class _OpenKey:
    """A key on the way from the root to where the walk is."""

    key: ReadableKey
    key_no: int
    path: str
    subkeys: Iterator[RawSubkey]
    damage_reported: bool = False


def _error_name(error: Exception) -> str:
    """Return the text stored for *error*: its type, as for files, so that two snapshots compare."""
    return type(error).__name__


class RegistryWalk:
    """One walk; it holds the open keys from the root down to the current one and nothing else.

    Args:
        keep_data_max_bytes: Larger data is passed on as its size and hash only.
        with_subkeys: Whether to go below the start key.
        take_damage: Returns the error of the first damaged record met since the last call, None without one.
    """

    def __init__(
        self,
        *,
        keep_data_max_bytes: int,
        with_subkeys: bool = True,
        take_damage: Callable[[], Exception | None] = lambda: None,
    ) -> None:
        self._keep = keep_data_max_bytes
        self._with_subkeys = with_subkeys
        self._take_damage = take_damage
        self._stack: list[_OpenKey] = []
        self._next_no = 0

    def items(self, open_start: Callable[[], ReadableKey]) -> Iterator[RegistryItem]:
        """Yield the start key, its values, then each subkey the same way, depth first.

        Args:
            open_start: Opens the start key; when that fails, the start key is one unread record.

        Yields:
            Keys and values. A failure follows the key it belongs to.
        """
        try:
            yield from self._enter(open_start, "")
            while self._stack:
                yield from self._step(self._stack[-1])
        finally:
            while self._stack:
                self._stack.pop().key.close()

    def _step(self, current: _OpenKey) -> Iterator[RegistryItem]:
        """Enter the next subkey of *current*, or leave it after the last one.

        A subkey is opened while its name is the one just listed: a damaged hive can hold two of one name.
        """
        try:
            subkey = next(current.subkeys, None)
        except READ_ERRORS as exc:
            yield RegistryKeyFailure(key_no=current.key_no, error=_error_name(exc), unread=True)
            subkey = None
        yield from self._damage(current)
        if subkey is None:
            self._stack.pop().key.close()
            return
        yield from self._enter(partial(current.key.open_subkey, subkey.name), join_key_path(current.path, subkey.name))

    def _enter(self, open_key: Callable[[], ReadableKey], path: str) -> Iterator[RegistryItem]:
        """Open a key and yield it with its values."""
        key_no = self._next_no
        self._next_no += 1
        try:
            key = open_key()
            current = _OpenKey(key=key, key_no=key_no, path=path, subkeys=iter(()))
            self._stack.append(current)
            last_write = key.info().last_modified_win_timestamp
        except READ_ERRORS as exc:
            yield RegistryKeyRecord(key_no=key_no, path=path, last_write=None, error=_error_name(exc), unread=True)
            return
        yield RegistryKeyRecord(key_no=key_no, path=path, last_write=last_write)
        yield from self._values(current)
        if self._with_subkeys:
            current.subkeys = key.subkeys()

    def _values(self, current: _OpenKey) -> Iterator[RegistryItem]:
        values = current.key.values()
        while True:
            try:
                value = next(values, None)
            except READ_ERRORS as exc:
                yield RegistryKeyFailure(key_no=current.key_no, error=_error_name(exc), unread=True)
                value = None
            yield from self._damage(current)
            if value is None:
                return
            yield self._value_record(current.key_no, value)

    def _value_record(self, key_no: int, value: RawValue) -> RegistryValueRecord:
        size = len(value.data)
        return RegistryValueRecord(
            key_no=key_no,
            name=safe_name(value.name),
            reg_type=value.reg_type,
            size=size,
            data=value.data if size <= self._keep else None,
            data_hash=hashlib.sha256(value.data).digest(),
        )

    def _damage(self, current: _OpenKey) -> Iterator[RegistryItem]:
        """Yield one failure for the first damaged record met while reading *current*."""
        error = self._take_damage()
        if error is not None and not current.damage_reported:
            current.damage_reported = True
            yield RegistryKeyFailure(key_no=current.key_no, error=_error_name(error), unread=False)


__all__ = ["READ_ERRORS", "ReadableKey", "RegistryWalk"]
