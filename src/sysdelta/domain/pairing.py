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
    * :func:`pair_rows` - pair two ascending streams of any records
    * :func:`pair_entries` - pair the file entries of two snapshots
    * :class:`RenamedFolders` - which folders of the rows seen so far were renamed in case
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Generic, NamedTuple, TypeVar

from .enums import EntryKind
from .records import file_ids_differ, own_name, raw_path

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator

    from .records import FileRecord


_T = TypeVar("_T")


class EntryPair(NamedTuple, Generic[_T]):
    """One entry of either side, or the two that are the same entry; never neither."""

    match_key: str
    old: _T | None
    new: _T | None


class _Unpaired(Generic[_T]):
    """The entries of the current group that have no partner yet: at most one per side.

    Rule 2 needs to know that a side has exactly one entry left, which is certain only at the end
    of the group. A second entry on a side settles it the other way: from then on nothing in the
    group can pair, so nothing is held, whatever the size of the group.
    """

    __slots__ = ("_key", "_new", "_old", "_settled")

    def __init__(self, key: str) -> None:
        self._key = key
        self._old: _T | None = None
        self._new: _T | None = None
        self._settled = False

    def add(self, pair: EntryPair[_T]) -> Iterator[EntryPair[_T]]:
        """Hold the one entry of *pair*, or yield it, and all that is held, once the group cannot pair."""
        if self._settled:
            yield pair
            return
        waiting = self._old if pair.old is not None else self._new
        if waiting is None:
            self._old = self._old if pair.old is None else pair.old
            self._new = self._new if pair.new is None else pair.new
            return
        self._settled = True
        yield from self._apart()
        yield pair

    def close(self) -> Iterator[EntryPair[_T]]:
        """End the group: yield what is held, as one pair when each side has its one entry."""
        if self._old is not None and self._new is not None:
            yield EntryPair(self._key, self._old, self._new)
        else:
            yield from self._apart()

    def _apart(self) -> Iterator[EntryPair[_T]]:
        old, new = self._old, self._new
        self._old = self._new = None
        if old is not None:
            yield EntryPair(self._key, old, None)
        if new is not None:
            yield EntryPair(self._key, None, new)


def _exact_name(record: FileRecord) -> tuple[str, str]:
    return record.rel_path, record.name_key or ""


def _by_exact_name(
    old: Iterable[tuple[str, _T]], new: Iterable[tuple[str, _T]], *, exact_name: Callable[[_T], tuple[str, str]]
) -> Iterator[EntryPair[_T]]:
    """Merge two ascending streams; an entry both have, by folded path and exact name, is one pair."""
    olds, news = iter(old), iter(new)
    left, right = next(olds, None), next(news, None)
    while left is not None and right is not None:
        left_key, right_key = (left[0], exact_name(left[1])), (right[0], exact_name(right[1]))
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


def pair_rows(
    old: Iterable[tuple[str, _T]],
    new: Iterable[tuple[str, _T]],
    *,
    exact_name: Callable[[_T], tuple[str, str]],
    is_own: Callable[[_T | None, _T | None], bool],
) -> Iterator[EntryPair[_T]]:
    """Pair the records of two ascending streams by the rules of the module docstring.

    Args:
        old: The earlier ``(match_key, record)`` rows, ascending by match key and exact name.
        new: The later rows, in the same order.
        exact_name: The exact name of a record, in the order the streams come in.
        is_own: As for :func:`pair_entries`.

    Yields:
        As :func:`pair_entries`.
    """
    group: str | None = None
    unpaired: _Unpaired[_T] = _Unpaired("")
    for pair in _by_exact_name(old, new, exact_name=exact_name):
        if pair.match_key != group:
            yield from unpaired.close()
            group, unpaired = pair.match_key, _Unpaired(pair.match_key)
        if (pair.old is not None and pair.new is not None) or is_own(pair.old, pair.new):
            yield pair
        else:
            yield from unpaired.add(pair)
    yield from unpaired.close()


def pair_entries(
    old: Iterable[tuple[str, FileRecord]],
    new: Iterable[tuple[str, FileRecord]],
    *,
    is_own: Callable[[FileRecord | None, FileRecord | None], bool],
) -> Iterator[EntryPair[FileRecord]]:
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
        >>> def names(pairs: Iterable[EntryPair[FileRecord]]) -> list[tuple[str | None, str | None]]:
        ...     return [(old and old.rel_path, new and new.rel_path) for _, old, new in pairs]
        >>> names(pair_entries(rows("a"), rows("A"), is_own=lambda old, new: False))
        [('a', 'A')]
        >>> names(pair_entries(rows("a"), rows("A", "a"), is_own=lambda old, new: False))
        [('a', 'a'), (None, 'A')]
    """
    return pair_rows(old, new, exact_name=_exact_name, is_own=is_own)


class RenamedFolders:
    """The folders renamed in case, kept only while rows below them can still come.

    A folder counts as renamed when it is paired under another case and the two file ids do not show
    two folders: ``d`` made anew in the place of a deleted ``D`` is another folder.

    A folder's row comes before the rows of what it holds, because its match key is a prefix of
    theirs. Every folder kept has a match key that is a prefix of the next one's, so their number is
    bounded by the length of a path, however many folders were renamed.

    Example:
        >>> from sysdelta.domain.records import FileRecord
        >>> def at(rel_path: str, kind: EntryKind = EntryKind.FILE) -> FileRecord:
        ...     return FileRecord(rel_path=rel_path, kind=kind)
        >>> renamed = RenamedFolders()
        >>> renamed.note(EntryPair("d", at("D", EntryKind.DIR), at("d", EntryKind.DIR)))
        >>> renamed.same_folder(at("D/x"), at("d/x")), renamed.same_folder(at("E/x"), at("e/x"))
        (True, False)
    """

    __slots__ = ("_kept",)

    def __init__(self) -> None:
        self._kept: list[tuple[str, bytes, bytes]] = []

    def note(self, pair: EntryPair[FileRecord]) -> None:
        """Take the next row of :func:`pair_entries`; every row must come here, in order."""
        while self._kept and not _can_come_below(self._kept[-1][0], pair.match_key):
            self._kept.pop()
        old, new = pair.old, pair.new
        if old is None or new is None or old.kind is not EntryKind.DIR or new.kind is not EntryKind.DIR:
            return
        if own_name(old) != own_name(new) and not file_ids_differ(old, new):
            self._kept.append((pair.match_key, raw_path(old), raw_path(new)))

    def same_folder(self, old: FileRecord, new: FileRecord) -> bool:
        """Tell whether the two records of the row noted last lie in the same folder.

        They do when their folders have the same path, or when every part in which the two paths
        differ is the name of a folder that was itself renamed.
        """
        old_folder, new_folder = _folder_of(raw_path(old)), _folder_of(raw_path(new))
        while old_folder != new_folder:
            renamed = any((before, after) == (old_folder, new_folder) for _, before, after in self._kept)
            if not renamed and old_folder.rpartition(b"/")[2] != new_folder.rpartition(b"/")[2]:
                return False
            old_folder, new_folder = _folder_of(old_folder), _folder_of(new_folder)
        return True


def _folder_of(path: bytes) -> bytes:
    """The path of the folder holding *path*; empty for the root."""
    return path.rpartition(b"/")[0]


def _can_come_below(folder_key: str, key: str) -> bool:
    """Tell whether *key*, or a later one, can be a match key below *folder_key*."""
    below = folder_key + "/"
    return key < below or key.startswith(below)


__all__ = ["EntryPair", "RenamedFolders", "pair_entries", "pair_rows"]
