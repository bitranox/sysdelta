"""Application data: requests, results, plans and the pinned column lists of the stores.

Example:
    >>> SNAPSHOT_COLUMNS[:3]
    ('root', 'path', 'rel_path')
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from ..domain.records import RootInfo

#: The columns of a snapshot row as ``show`` and ``export`` stream them, in this order.
SNAPSHOT_COLUMNS: Final = (
    "root",
    "path",
    "rel_path",
    "kind",
    "size",
    "mode",
    "uid",
    "gid",
    "owner",
    "group",
    "win_attributes",
    "reparse_tag",
    "link_target",
    "file_id",
    "nlink",
    "mtime_ns",
    "ctime_ns",
    "atime_ns",
    "birth_ns",
    "acl_hash",
    "acl_text",
    "exe_type",
    "signature",
    "hash_state",
    "content_hash",
    "error",
)


@dataclass(frozen=True, slots=True, kw_only=True)
class StoredRoot:
    """One root as a finished snapshot holds it, with its row counters.

    Attributes:
        root_id: The root's number in the store (1, 2, ... in the order it was added).
        info: The root's description.
        entries: How many entries were stored for the root.
        errors: How many of those entries could not be read.
    """

    root_id: int
    info: RootInfo
    entries: int
    errors: int


__all__ = [
    "SNAPSHOT_COLUMNS",
    "StoredRoot",
]
