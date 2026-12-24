r"""What changed between the registry entries of one root in two snapshots.

The keys and values of a root come as one ascending stream (:func:`row_order`): a key, its values, then
everything below it. Which entry is which follows the rules of :mod:`~sysdelta.domain.pairing`.

What a side lacks in or below a key it could not read whole is unknown, not deleted, so it is not reported.

Example:
    >>> from sysdelta.domain.registry import RegistryKeyRecord
    >>> row = RegistryRow(path="A", record=RegistryKeyRecord(key_no=0, path="A", last_write=1))
    >>> [change.classification.category.value for change in registry_changes([row], [])]
    ['deleted']
"""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING, Final, NamedTuple

from .enums import DiffCategory
from .own_traces import is_own_trace
from .pairing import EntryPair, pair_rows
from .registry import (
    MATCH_SEPARATOR,
    RegistryKeyRecord,
    RegistryValueRecord,
    classify_key_pair,
    classify_value_pair,
    registry_match_key,
)

if TYPE_CHECKING:
    from collections.abc import Collection, Iterable, Iterator

    from .classify import Classification

#: Separates a key's path from a value's name in a match key; it sorts before MATCH_SEPARATOR.
_VALUE_SEPARATOR: Final = "\x00"


class RegistryRow(NamedTuple):
    """One key or value with the path of its key."""

    path: str
    record: RegistryKeyRecord | RegistryValueRecord


class RegistryChange(NamedTuple):
    """One difference; ``old`` or ``new`` is None when only the other snapshot has the entry."""

    match_key: str
    old: RegistryRow | None
    new: RegistryRow | None
    classification: Classification


def _match_key(row: RegistryRow) -> str:
    key = registry_match_key(row.path)
    if isinstance(row.record, RegistryKeyRecord):
        return key
    return f"{key}{_VALUE_SEPARATOR}{registry_match_key(row.record.name)}"


def _exact_name(row: RegistryRow) -> tuple[str, str]:
    return row.path, "" if isinstance(row.record, RegistryKeyRecord) else row.record.name


def row_order(row: RegistryRow) -> tuple[str, tuple[str, str]]:
    """Return the sort key of the order :func:`registry_changes` needs its streams in."""
    return _match_key(row), _exact_name(row)


class _UnreadPart:
    """The topmost key around the current entry that one side could not read whole."""

    __slots__ = ("_key",)

    def __init__(self) -> None:
        self._key: str | None = None

    def holds(self, match_key: str) -> bool:
        """Tell whether an entry lies in or below that key; the root key holds every entry."""
        if self._key is None:
            return False
        return not self._key or match_key.startswith((self._key + _VALUE_SEPARATOR, self._key + MATCH_SEPARATOR))

    def enter(self, match_key: str, record: RegistryKeyRecord | None) -> None:
        # A damaged key below another one must not end what is unknown because of the upper one.
        if record is not None and record.error is not None and not self.holds(match_key):
            self._key = match_key


class _KeyState:
    """What the last key pair says about the entries that follow it."""

    __slots__ = ("same_last_write", "unread_new", "unread_old")

    def __init__(self) -> None:
        self.unread_old = _UnreadPart()
        self.unread_new = _UnreadPart()
        self.same_last_write = False

    def enter(self, match_key: str, old: RegistryKeyRecord | None, new: RegistryKeyRecord | None) -> None:
        self.same_last_write = (
            old is not None and new is not None and old.last_write is not None and old.last_write == new.last_write
        )
        self.unread_old.enter(match_key, old)
        self.unread_new.enter(match_key, new)

    def is_unknown(self, pair: EntryPair[RegistryRow]) -> bool:
        """Tell whether the side that lacks the entry could have lost it to a read error or damage."""
        return (pair.old is None and self.unread_old.holds(pair.match_key)) or (
            pair.new is None and self.unread_new.holds(pair.match_key)
        )


def _key_of(row: RegistryRow | None) -> RegistryKeyRecord | None:
    return row.record if row is not None and isinstance(row.record, RegistryKeyRecord) else None


def _value_of(row: RegistryRow | None) -> RegistryValueRecord | None:
    return row.record if row is not None and isinstance(row.record, RegistryValueRecord) else None


def _classified(pair: EntryPair[RegistryRow], state: _KeyState) -> Classification | None:
    """Classify one pair, noting in *state* what a key says about its values."""
    old, new = _key_of(pair.old), _key_of(pair.new)
    if old is not None or new is not None:
        state.enter(pair.match_key, old, new)
        return classify_key_pair(old, new)
    return classify_value_pair(_value_of(pair.old), _value_of(pair.new), same_last_write=state.same_last_write)


def _is_own(pair: EntryPair[RegistryRow], category: DiffCategory, programs: Collection[str]) -> bool:
    """Tell whether a change is one Windows makes when a program runs: a new or newer value, its key written."""
    if not programs or pair.new is None or category not in {DiffCategory.ADDED, DiffCategory.MODIFIED}:
        return False
    sides = [pair.new] if pair.old is None else [pair.old, pair.new]
    return all(is_own_trace(_value_of(row), key_path=row.path, programs=programs) for row in sides)


def registry_changes(
    old: Iterable[RegistryRow], new: Iterable[RegistryRow], *, own_programs: Collection[str] = ()
) -> Iterator[RegistryChange]:
    """Compare the registry entries of one root in two snapshots.

    Args:
        old: The earlier snapshot's rows, ascending by :func:`row_order`.
        new: The later snapshot's rows, in the same order.
        own_programs: Full paths of the programs that took the snapshots; what Windows notes about them is ``self``.
            Pass them only for the ``SYSTEM`` hive of one running Windows.

    Yields:
        Every difference, a key before its values and these before the keys below it. Memory does not
        grow with the streams.
    """
    state = _KeyState()
    pairs = pair_rows(
        ((_match_key(row), row) for row in old),
        ((_match_key(row), row) for row in new),
        exact_name=_exact_name,
        is_own=lambda _old, _new: False,
    )
    for pair in pairs:
        if state.is_unknown(pair):
            continue
        classification = _classified(pair, state)
        if classification is not None:
            if _is_own(pair, classification.category, own_programs):
                classification = replace(classification, category=DiffCategory.SELF)
            yield RegistryChange(pair.match_key, pair.old, pair.new, classification)


__all__ = ["RegistryChange", "RegistryRow", "registry_changes", "row_order"]
