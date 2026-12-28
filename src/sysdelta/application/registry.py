r"""Storing the registry part of a snapshot.

The items of a walk are written in batches that end at a number of rows or at
:data:`BATCH_DATA_MAX_BYTES` of names and value data, whichever comes first, so memory does not
grow with the registry.

Example:
    >>> from sysdelta.domain.registry import RegistryKeyRecord
    >>> keys = [RegistryKeyRecord(key_no=number, path="k", last_write=1) for number in range(3)]
    >>> [len(batch) for batch in registry_batches(iter(keys), max_rows=2)]
    [2, 1]
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

from ..domain.enums import NoticeCode, SourceKind
from ..domain.registry import RegistryKeyRecord, RegistryValueRecord, full_key_path
from .models import Notice
from .tally import PathTally

if TYPE_CHECKING:
    from collections.abc import Iterator

    from ..domain.registry import RegistryItem
    from .ports import RegistryReading, SnapshotSink

#: A batch is written once its paths, names and value data reach this many bytes or characters.
BATCH_DATA_MAX_BYTES: Final = 16 * 1024 * 1024


def _weight(item: RegistryItem) -> int:
    if isinstance(item, RegistryKeyRecord):
        return len(item.path)
    if isinstance(item, RegistryValueRecord):
        return len(item.name) + len(item.data or b"")
    return len(item.error)


def registry_batches(
    items: Iterator[RegistryItem], *, max_rows: int, max_bytes: int = BATCH_DATA_MAX_BYTES
) -> Iterator[tuple[RegistryItem, ...]]:
    """Group *items* into batches, in their order.

    Args:
        items: The items of a walk.
        max_rows: The most items of a batch.
        max_bytes: A batch ends once its items weigh this much.

    Yields:
        Batches that are never empty.
    """
    batch: list[RegistryItem] = []
    weight = 0
    for item in items:
        batch.append(item)
        weight += _weight(item)
        if len(batch) >= max_rows or weight >= max_bytes:
            yield tuple(batch)
            batch = []
            weight = 0
    if batch:
        yield tuple(batch)


@dataclass(slots=True)
class _OpenKey:
    """A key on the way from the root to the current one, and whether it was counted."""

    record: RegistryKeyRecord
    counted: bool = False


class UnreadKeys:
    r"""Counts the keys that could not be read whole, each once, and keeps the paths of the first few.

    It holds the keys from the root down to the current one, because a key can fail after the keys
    below it were passed on.
    """

    def __init__(self) -> None:
        """Start with nothing counted."""
        self.tally = PathTally()
        self._label = ""
        self._open: list[_OpenKey] = []

    def watch(self, label: str, items: Iterator[RegistryItem]) -> Iterator[RegistryItem]:
        """Pass on the items of one root's walk and count its unread keys.

        Args:
            label: The label of the root.
            items: The items of its walk.

        Yields:
            The same items.
        """
        self._label = label
        self._open.clear()
        for item in items:
            if isinstance(item, RegistryKeyRecord):
                self._enter(item)
            if not isinstance(item, RegistryValueRecord) and item.unread:
                self._count(item.key_no)
            yield item

    def _enter(self, record: RegistryKeyRecord) -> None:
        while self._open and not _is_below(record.path, self._open[-1].record.path):
            self._open.pop()
        self._open.append(_OpenKey(record))

    def _count(self, key_no: int) -> None:
        for key in reversed(self._open):
            if key.record.key_no == key_no:
                if not key.counted:
                    key.counted = True
                    self.tally.add(full_key_path(self._label, key.record.path))
                return


def _is_below(path: str, parent: str) -> bool:
    return bool(path) if not parent else path.startswith(parent + "\\")


def store_registry(
    reading: RegistryReading, sink: SnapshotSink, *, max_rows: int
) -> tuple[tuple[int, ...], tuple[Notice, ...]]:
    """Walk every root of *reading* into *sink*.

    Args:
        reading: The open registry.
        sink: The snapshot being written.
        max_rows: The most items written in one batch.

    Returns:
        The root ids in the order of ``reading.roots``, and the warnings.
    """
    unread = UnreadKeys()
    root_ids: list[int] = []
    roots = tuple(reading.roots)
    for info in roots:
        root_id = sink.add_root(info)
        for batch in registry_batches(unread.watch(info.label, reading.walk(info)), max_rows=max_rows):
            sink.add_registry_items(root_id, batch)
        root_ids.append(root_id)
    notices = list(reading.notices)
    if unread.tally.count:
        notices.append(
            _unread_notice(unread.tally, live=any(info.source_kind is SourceKind.REGISTRY for info in roots))
        )
    return tuple(root_ids), tuple(notices)


def _unread_notice(tally: PathTally, *, live: bool) -> Notice:
    rest = tally.count - len(tally.examples)
    more = f" and {rest} more" if rest else ""
    keys = "1 registry key" if tally.count == 1 else f"{tally.count} registry keys"
    message = (
        f"{keys} could not be read whole: {', '.join(tally.examples)}{more}; "
        "what lies below is not recorded, see the error column"
    )
    if live:
        message += (
            ". Without administrator rights (an elevated command prompt) fewer keys can be read; "
            "SAM and SECURITY need --protected-hives"
        )
    return Notice(code=NoticeCode.REGISTRY_UNREAD, message=message)


__all__ = ["BATCH_DATA_MAX_BYTES", "UnreadKeys", "registry_batches", "store_registry"]
