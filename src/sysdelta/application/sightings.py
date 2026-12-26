r"""Which roots of a diff the logs of ``procmon`` never mention, and the warning about them.

A snapshot keeps the spelling of its root. When the log spells the same place differently, no event meets any
change of the root, and the changes look like changes nobody made. One event of any kind at or below the root
shows that both spell it the same.

Example:
    >>> from sysdelta.application.models import DiffRootPaths
    >>> root = DiffRootPaths(
    ...     label="Z", old_os_path="Z:\\", new_os_path="Z:\\", case_insensitive=True, is_registry=False
    ... )
    >>> sightings = RootSightings([root])
    >>> sightings.note(SubjectKind.FILE, ["c:\x01work"])
    >>> [unseen.label for unseen in sightings.unseen(user_sid=None)]
    ['Z']
    >>> sightings.note(SubjectKind.FILE, ["z:\x01a.txt"])
    >>> list(sightings.unseen(user_sid=None))
    []
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from ..domain.enums import NoticeCode, SubjectKind
from ..domain.procmon_paths import event_subject, hive_keys, is_at_or_below, shown_sid
from .models import Notice
from .tally import PathTally

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator, Sequence

    from .models import DiffRootPaths


def _folder_keys(root: DiffRootPaths) -> set[str]:
    paths = (root.old_os_path, root.new_os_path)
    return {event_subject(SubjectKind.FILE, path).subject.key for path in paths if path is not None}


class RootSightings:
    """Remembers which names of the roots no event was seen at or below yet.

    It holds the names of the roots and nothing of the events, and a name is dropped once it was seen, so that a
    long log is not searched for it again.
    """

    def __init__(self, roots: Sequence[DiffRootPaths]) -> None:
        """Start with every name of *roots* unseen."""
        self._roots = roots
        self._files = {key for root in roots if not root.is_registry for key in _folder_keys(root)}
        # Who HKCU is turns out after the last event, so it is watched for every user's hive.
        hives = [root.label for root in roots if root.is_registry]
        self._keys = {key for label in hives for key in hive_keys(label, user_sid=shown_sid(label))}

    def note(self, kind: SubjectKind, keys: Iterable[str]) -> None:
        """Take note of an event that names *keys*, all of the sort *kind*."""
        unseen = self._files if kind == SubjectKind.FILE else self._keys
        for key in keys:
            unseen.difference_update([top for top in unseen if is_at_or_below(key, top)])

    def unseen(self, *, user_sid: str | None) -> Iterator[DiffRootPaths]:
        """Yield the roots no event was seen in; *user_sid* is the user the log calls ``HKCU``."""
        for root in self._roots:
            keys = hive_keys(root.label, user_sid=user_sid) if root.is_registry else _folder_keys(root)
            if (self._keys if root.is_registry else self._files).issuperset(keys):
                yield root


def unseen_notice(roots: Iterable[DiffRootPaths]) -> Notice | None:
    """Return the ``LOG_ROOT_UNSEEN`` notice about *roots*, None when there are none.

    Args:
        roots: The roots with changes that no event lies in.
    """
    found = PathTally()
    for root in roots:
        found.add(root.label if root.is_registry else root.new_os_path or root.old_os_path or root.label)
    if not found.count:
        return None
    named = ", ".join(found.examples)
    rest = found.count - len(found.examples)
    where = named if found.count == 1 else f"{found.count} places"
    listed = "" if found.count == 1 else f": {named}" + (f" and {rest} more" if rest else "")
    message = (
        f"no event of the log lies in {where} where the diff has changes{listed}; the log may name the place "
        "differently (a short name, a mapped drive, a hive file with a name of its own), or was filtered"
    )
    return Notice(code=NoticeCode.LOG_ROOT_UNSEEN, message=message)


__all__ = ["RootSightings", "unseen_notice"]
