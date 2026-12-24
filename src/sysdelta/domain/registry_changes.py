r"""What changed between the registry entries of one root in two snapshots.

The keys and values of a root come as one ascending stream (:func:`row_order`): a key, its values, then
everything below it. Which entry is which follows the rules of :mod:`~sysdelta.domain.pairing`.

What lies below a key that one side could not read is unknown, not deleted, so nothing is reported there.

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


def _is_below(match_key: str, unread: str | None) -> bool:
    """Tell whether an entry lies in or below the unread key *unread*; the root key holds every entry."""
    if unread is None:
        return False
    return not unread or match_key.startswith((unread + _VALUE_SEPARATOR, unread + MATCH_SEPARATOR))


class _KeyState:
    """What the last key pair says about the entries that follow it."""

    __slots__ = ("same_last_write", "unread")

    def __init__(self) -> None:
        self.unread: str | None = None
        self.same_last_write = False

    def enter(self, match_key: str, old: RegistryKeyRecord | None, new: RegistryKeyRecord | None) -> None:
        self.same_last_write = (
            old is not None and new is not None and old.last_write is not None and old.last_write == new.last_write
        )
        if (old is not None and old.unread) or (new is not None and new.unread):
            self.unread = match_key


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


def registry_changes(
    old: Iterable[RegistryRow], new: Iterable[RegistryRow], *, own_programs: Collection[str] = ()
) -> Iterator[RegistryChange]:
    """Compare the registry entries of one root in two snapshots.

    Args:
        old: The earlier snapshot's rows, ascending by :func:`row_order`.
        new: The later snapshot's rows, in the same order.
        own_programs: Full paths of the programs that took the snapshots; what Windows notes about them is ``self``.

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
        if _is_below(pair.match_key, state.unread):
            continue
        classification = _classified(pair, state)
        if classification is not None:
            if is_own_trace(
                _value_of(pair.new), key_path="" if pair.new is None else pair.new.path, programs=own_programs
            ):
                classification = replace(classification, category=DiffCategory.SELF)
            yield RegistryChange(pair.match_key, pair.old, pair.new, classification)


__all__ = ["RegistryChange", "RegistryRow", "registry_changes", "row_order"]
