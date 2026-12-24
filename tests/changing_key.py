"""A stand-in for a live registry key whose siblings come and go while it is read."""

from __future__ import annotations

from typing import TYPE_CHECKING

from lib_registry import KeyInfo, RawSubkey, RegistryKeyNotFoundError

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from lib_registry import RawValue


class ChangingKey:
    """A live key: the subkeys it lists next are those it has at that moment, taken by their position."""

    def __init__(self, tree: dict[str, list[str]], path: str, changes: dict[str, Callable[[], None]]) -> None:
        self._tree, self._path, self._changes = tree, path, changes
        changes.pop(path, lambda: None)()

    def _require(self, path: str) -> None:
        parent, _, name = path.rpartition("\\")
        if parent:
            self._require(parent)
        if path and name not in self._tree[parent]:
            msg = f"registry key not found: {path}"
            raise RegistryKeyNotFoundError(msg)

    def info(self) -> KeyInfo:
        self._require(self._path)
        return KeyInfo(number_of_subkeys=0, number_of_values=0, last_modified_win_timestamp=1)

    def subkeys(self) -> Iterator[RawSubkey]:
        self._require(self._path)
        position = 0
        while position < len(self._tree[self._path]):
            yield RawSubkey(self._tree[self._path][position], 1)
            position += 1

    def values(self) -> Iterator[RawValue]:
        return iter(())

    def open_subkey(self, name: str) -> ChangingKey:
        path = f"{self._path}\\{name}"
        self._require(path)
        self._tree.setdefault(path, [])
        return ChangingKey(self._tree, path, self._changes)

    def close(self) -> None:
        """Hold nothing."""
