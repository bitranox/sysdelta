"""Which entry of one snapshot is which entry of the other.

On a root that ignores letter case, several names can fold to one path: ``README`` beside
``readme``, or ``strasse`` beside its sharp-s spelling. A snapshot only records the folded path and
the exact name; which entry is which can be decided only here, where both snapshots are visible.
Entries with the same folded path form a group. Within a group:

1. entries with exactly the same name are paired;
2. the one entry left on each side, if there is exactly one, is a rename that changed only case;
3. everything else that is left was added or deleted. Nothing is guessed.

An own file of sysdelta takes part in rule 1 only: a user's ``OUT.sdsnap`` never becomes the new
name of the output ``out.sdsnap``.

Entries are paired independently of their directories: with old ``D/x`` and new ``D/`` and
``d/x``, the two ``x`` are one entry, although ``D`` still exists.

Contents:
    * :class:`EntryPair` - one row of the pairing
    * :func:`pair_entries` - pair two ascending streams
"""

from __future__ import annotations

from typing import TYPE_CHECKING, NamedTuple

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator

    from .records import FileRecord


class EntryPair(NamedTuple):
    """One entry of either side, or the two that are the same entry; never neither."""

    match_key: str
    old: FileRecord | None
    new: FileRecord | None


class _Unpaired:
    """The entries of the current group that have no partner yet: at most one per side.

    Rule 2 needs to know that a side has exactly one entry left, which is certain only at the end
    of the group. A second entry on a side settles it the other way: from then on nothing in the
    group can pair, so nothing is held, whatever the size of the group.
    """

    __slots__ = ("_key", "_new", "_old", "_settled")

    def __init__(self, key: str) -> None:
        self._key = key
        self._old: FileRecord | None = None
        self._new: FileRecord | None = None
        self._settled = False

    def add(self, pair: EntryPair) -> Iterator[EntryPair]:
        """Hold the one entry of *pair*, or yield it, and all that is held, once the group cannot pair."""
        if self._settled:
            yield pair
            return
        waiting = self._old if pair.old is not None else self._new
        if waiting is None:
            self._old, self._new = pair.old or self._old, pair.new or self._new
            return
        self._settled = True
        yield from self._apart()
        yield pair

    def close(self) -> Iterator[EntryPair]:
        """End the group: yield what is held, as one pair when each side has its one entry."""
        if self._old is not None and self._new is not None:
            yield EntryPair(self._key, self._old, self._new)
        else:
            yield from self._apart()

    def _apart(self) -> Iterator[EntryPair]:
        old, new = self._old, self._new
        self._old = self._new = None
        if old is not None:
            yield EntryPair(self._key, old, None)
        if new is not None:
            yield EntryPair(self._key, None, new)


def _sort_key(row: tuple[str, FileRecord]) -> tuple[str, str, str]:
    key, record = row
    return key, record.rel_path, record.name_key or ""


def _by_exact_name(old: Iterable[tuple[str, FileRecord]], new: Iterable[tuple[str, FileRecord]]) -> Iterator[EntryPair]:
    """Merge two ascending streams; an entry both have, by folded path and exact name, is one pair."""
    olds, news = iter(old), iter(new)
    left, right = next(olds, None), next(news, None)
    while left is not None and right is not None:
        left_key, right_key = _sort_key(left), _sort_key(right)
        if left_key < right_key:
            yield EntryPair(left[0], left[1], None)
            left = next(olds, None)
        elif right_key < left_key:
            yield EntryPair(right[0], None, right[1])
            right = next(news, None)
        else:
            yield EntryPair(left[0], left[1], right[1])
            left, right = next(olds, None), next(news, None)
    while left is not None:
        yield EntryPair(left[0], left[1], None)
        left = next(olds, None)
    while right is not None:
        yield EntryPair(right[0], None, right[1])
        right = next(news, None)


def pair_entries(
    old: Iterable[tuple[str, FileRecord]],
    new: Iterable[tuple[str, FileRecord]],
    *,
    is_own: Callable[[FileRecord | None, FileRecord | None], bool],
) -> Iterator[EntryPair]:
    r"""Pair the entries of one root in two snapshots; see the module docstring for the rules.

    At most one entry per side is held at any time, so memory does not grow with the streams or
    with the size of a group.

    Args:
        old: The earlier snapshot's ``(match_key, record)`` rows, strictly ascending by match key,
            relative path and name key (None counting as empty).
        new: The later snapshot's rows, in the same order.
        is_own: Whether an entry, given as its old and its new record, is sysdelta's own
            (:meth:`~sysdelta.domain.classify.OwnNames.has_files`). Such an entry pairs only with
            the entry of the same name.

    Yields:
        Every entry of both streams exactly once, groups ascending by match key. Rows inside a
        group come in a fixed order that is not the order of their names.

    Example:
        >>> from sysdelta.domain.enums import EntryKind
        >>> from sysdelta.domain.records import FileRecord
        >>> def rows(*names: str) -> list[tuple[str, FileRecord]]:
        ...     return [(name.casefold(), FileRecord(rel_path=name, kind=EntryKind.FILE)) for name in names]
        >>> def names(pairs: Iterable[EntryPair]) -> list[tuple[str | None, str | None]]:
        ...     return [(old and old.rel_path, new and new.rel_path) for _, old, new in pairs]
        >>> names(pair_entries(rows("a"), rows("A"), is_own=lambda old, new: False))
        [('a', 'A')]
        >>> names(pair_entries(rows("a"), rows("A", "a"), is_own=lambda old, new: False))
        [('a', 'a'), (None, 'A')]
    """
    group: str | None = None
    unpaired = _Unpaired("")
    for pair in _by_exact_name(old, new):
        if pair.match_key != group:
            yield from unpaired.close()
            group, unpaired = pair.match_key, _Unpaired(pair.match_key)
        if (pair.old and pair.new) or is_own(pair.old, pair.new):
            yield pair
        else:
            yield from unpaired.add(pair)
    yield from unpaired.close()


__all__ = ["EntryPair", "pair_entries"]
