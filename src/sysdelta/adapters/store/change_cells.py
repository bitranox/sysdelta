"""The checked cells of change rows, for every reader of a diff or of a result of ``procmon``.

Each function returns the cell in its own type and raises
:class:`~sysdelta.domain.errors.StoreFormatError`, naming the file and the column, for a cell that holds
anything else.

Example:
    >>> from pathlib import PurePath
    >>> changed_cell('["size"]', PurePath("x.sddiff"))
    ['size']
"""

from __future__ import annotations

import json
from enum import StrEnum
from typing import TYPE_CHECKING, Final, TypeVar, cast

from ...domain.enums import DiffCategory, EntryKind, RegistryEntryKind
from ...domain.errors import StoreFormatError
from .connection import schema_error
from .diff import DIFF_SCHEMA_VERSION

if TYPE_CHECKING:
    import sqlite3
    from pathlib import Path

_Member = TypeVar("_Member", bound=StrEnum)

#: Every kind a change row can hold.
_KINDS: Final = frozenset(kind.value for kinds in (EntryKind, RegistryEntryKind) for kind in kinds)


def text_cell(value: object, column: str, path: Path) -> str:
    """A cell that holds text."""
    if not isinstance(value, str):
        raise StoreFormatError(f"{path}: invalid change row: {column} is not text")
    return value


def optional_text_cell(value: object, column: str, path: Path) -> str | None:
    """A cell that holds text or nothing."""
    return None if value is None else text_cell(value, column, path)


def int_cell(value: object, column: str, path: Path) -> int:
    """A cell that holds an integer."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise StoreFormatError(f"{path}: invalid change row: {column} is not an integer")
    return value


def optional_int_cell(value: object, column: str, path: Path) -> int | None:
    """A cell that holds an integer or nothing."""
    return None if value is None else int_cell(value, column, path)


def optional_kind_cell(value: object, column: str, path: Path) -> str | None:
    """The stored kind of a filesystem or registry entry, as its stored text."""
    if value is None:
        return None
    kind = text_cell(value, column, path)
    if kind not in _KINDS:
        raise StoreFormatError(f"{path}: invalid change row: {column} holds unknown kind {value!r}")
    return kind


def changed_cell(value: object, path: Path) -> list[str]:
    """The stored ``changed`` JSON as a list of field names."""
    try:
        decoded: object = json.loads(text_cell(value, "changed", path))
    except json.JSONDecodeError as exc:
        raise StoreFormatError(f"{path}: invalid change row: changed is not JSON") from exc
    if not isinstance(decoded, list):
        raise StoreFormatError(f"{path}: invalid change row: changed is not a JSON array")
    # json.loads builds an array as a list of JSON values.
    items = cast("list[object]", decoded)
    return [text_cell(item, "changed", path) for item in items]


def flag_cell(value: object, column: str, path: Path) -> int:
    """A cell that holds 0 or 1."""
    if isinstance(value, int) and not isinstance(value, bool) and value in (0, 1):
        return value
    raise StoreFormatError(f"{path}: invalid change row: {column} is not 0 or 1")


def enum_cell(members: type[_Member], value: object, column: str, path: Path) -> _Member:
    """A cell that holds the value of one of *members*."""
    text = text_cell(value, column, path)
    try:
        return members(text)
    except ValueError as exc:
        raise StoreFormatError(f"{path}: invalid change row: unknown {column} {value!r}") from exc


def category_cell(value: object, path: Path) -> DiffCategory:
    """The category of a change."""
    return enum_cell(DiffCategory, value, "category", path)


def require_root(stored: sqlite3.Row, path: Path) -> None:
    """Refuse a change row whose root has no ``roots`` row.

    The query joins ``roots`` with a LEFT JOIN so such a row still arrives here: an inner join
    would leave it out of the listing, its total and the export without a word.
    """
    if stored["root_label"] is None:
        raise StoreFormatError(f"{path}: invalid change row: root {stored['root']!r} has no roots row")


def check_diff_version(user_version: int, path: Path) -> None:
    """Refuse a diff whose schema has another version than this release reads."""
    if user_version != DIFF_SCHEMA_VERSION:
        raise schema_error(
            path,
            kind="diff",
            found=user_version,
            supported=DIFF_SCHEMA_VERSION,
            redo="compare the two snapshots again",
        )


__all__ = [
    "category_cell",
    "changed_cell",
    "check_diff_version",
    "enum_cell",
    "flag_cell",
    "int_cell",
    "optional_int_cell",
    "optional_kind_cell",
    "optional_text_cell",
    "require_root",
    "text_cell",
]
