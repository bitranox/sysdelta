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


@dataclass(frozen=True, slots=True, kw_only=True)
class WalkPlan:
    """What a walk of one root leaves out and where it stops.

    Attributes:
        excludes: The user's exclude rules in ``.gitignore`` syntax, applied after the defaults.
        skip_keys: ``absolute_key`` forms (folded with the root's case sensitivity) of paths
            that must produce no row: the snapshot's own output and partial file.
        one_file_system: Do not descend into a directory on another device than the root.

    Example:
        >>> WalkPlan().one_file_system
        False
    """

    excludes: tuple[str, ...] = ()
    skip_keys: frozenset[str] = frozenset()
    one_file_system: bool = False


__all__ = [
    "SNAPSHOT_COLUMNS",
    "StoredRoot",
    "WalkPlan",
]
