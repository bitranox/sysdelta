r"""What the views of a stored list of changes share: which rows a query keeps, and the open file behind them.

A change is visible by the rule of :func:`~sysdelta.domain.classify.summarise` under ``include``, and must be of
one of ``categories`` when that set is not empty. ``path_glob`` is matched with :func:`fnmatch.fnmatchcase`
against the row's ``path``, both with ``\`` turned into ``/`` and both case-folded on a case-insensitive root, so
``*`` crosses ``/``. ``all_rows`` keeps every row.

Example:
    >>> _normalised("C:\\data\\A", case_insensitive=True)
    'c:/data/a'
"""

from __future__ import annotations

import fnmatch
import sqlite3
from itertools import product
from typing import TYPE_CHECKING, cast

from ...domain.classify import summarise
from ...domain.enums import DiffCategory
from .connection import fetched_rows, store_error

if TYPE_CHECKING:
    from collections.abc import Callable, Generator, Iterator, Mapping, Sequence
    from pathlib import Path

    from ...application.models import ResultFacts, RowQuery
    from ...domain.enums import IncludeGroup, StoreKind

Row = dict[str, object]
_TallyKey = tuple[DiffCategory, bool, bool]


def _normalised(path: str, *, case_insensitive: bool) -> str:
    """*path* (or a glob) as it is matched: ``\\`` as ``/``, case-folded on a case-insensitive root."""
    text = path.replace("\\", "/")
    return text.casefold() if case_insensitive else text


class PathMatcher:
    """``query.path_glob`` prepared once for each case setting a root can have."""

    def __init__(self, glob: str | None) -> None:
        self._folded = None if glob is None else _normalised(glob, case_insensitive=True)
        self._exact = None if glob is None else _normalised(glob, case_insensitive=False)

    def matches(self, path: str, *, case_insensitive: bool) -> bool:
        """Tell whether *path*, of a root with this case setting, matches; without a glob every path does."""
        glob = self._folded if case_insensitive else self._exact
        if glob is None:
            return True
        return fnmatch.fnmatchcase(_normalised(path, case_insensitive=case_insensitive), glob)


def visible_keys(include: frozenset[IncludeGroup]) -> frozenset[_TallyKey]:
    """Every ``(category, noise, volatile)`` that ``summarise`` counts as visible under *include*.

    Asking ``summarise`` itself, once per key, keeps one definition of visibility.
    """
    keys = product(DiffCategory, (False, True), (False, True))
    return frozenset(key for key in keys if summarise({key: 1}, include=include)[0][key[0]] == 1)


class ChangeFilter:
    """``query`` prepared once: the visible tally keys, the categories and the path matcher."""

    def __init__(self, query: RowQuery) -> None:
        self._all = query.all_rows
        self._visible = visible_keys(query.include)
        self._categories = query.categories
        self._matcher = PathMatcher(query.path_glob)

    def keeps(self, row: Row, category: DiffCategory, *, case_insensitive: bool) -> bool:
        """Tell whether the query keeps *row*, a change of *category* in a root with this case setting."""
        if self._all:
            return True
        if (category, row["noise"] == 1, row["volatile"] == 1) not in self._visible:
            return False
        if self._categories and category not in self._categories:
            return False
        return self._matcher.matches(cast("str", row["path"]), case_insensitive=case_insensitive)


def selected_rows(
    connection: sqlite3.Connection, sql: str, path: Path, parameters: Sequence[str | int] = ()
) -> Generator[sqlite3.Row]:
    """Run *sql* on the store *path* and yield its rows one at a time; closing the generator closes the cursor.

    Raises:
        StoreFormatError: The file turned out not to be a SQLite database.
        StoreAccessError: A row could not be read.
    """
    try:
        cursor = connection.execute(sql, parameters)
    except sqlite3.Error as exc:
        raise store_error(exc, path) from exc
    try:
        yield from fetched_rows(cursor, path)
    finally:
        cursor.close()


class ChangeView:
    """The :class:`~sysdelta.application.ports.StoreView` of an open store that lists changes.

    Args:
        kind: The kind of the store.
        connection: The open connection; :meth:`close` closes it.
        read: Yields the rows a query keeps.
    """

    def __init__(
        self,
        kind: StoreKind,
        connection: sqlite3.Connection,
        read: Callable[[RowQuery], Generator[Mapping[str, object]]],
    ) -> None:
        self._kind = kind
        self._connection = connection
        self._read = read
        self._streams: list[Generator[object]] = []

    @property
    def kind(self) -> StoreKind:
        return self._kind

    def result_facts(self) -> ResultFacts | None:
        return None

    def rows(self, query: RowQuery) -> Iterator[Mapping[str, object]]:
        stream = self._read(query)
        self.end_on_close(stream)
        return stream

    def end_on_close(self, stream: Generator[object]) -> None:
        """Have :meth:`close` end *stream*, so that no cursor of it stays open."""
        self._streams.append(stream)

    def close(self) -> None:
        for stream in self._streams:
            stream.close()
        self._streams.clear()
        self._connection.close()


__all__ = ["ChangeFilter", "ChangeView", "PathMatcher", "Row", "selected_rows", "visible_keys"]
