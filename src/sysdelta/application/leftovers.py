"""The warning about partial files that other runs left beside an output.

A run writes a partial file beside its output and renames it when it is complete, so a run that was killed leaves
one behind. It looks like the file of a run that is still writing, so it is named, never deleted.

Example:
    >>> from pathlib import PurePosixPath
    >>> search = search_leftovers([PurePosixPath("/opt/a.sdsnap.0123456789abcdef.partial")])
    >>> notice = leftover_notice("/opt/a.sdsnap", search)
    >>> notice.code.value if notice else None
    'leftover_partials'
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from ..domain.enums import NoticeCode
from ..domain.paths import safe_text
from .models import Notice
from .tally import PathTally

if TYPE_CHECKING:
    from collections.abc import Iterable
    from pathlib import PurePath


@dataclass(frozen=True, slots=True, kw_only=True)
class LeftoverSearch:
    """What a look for leftover partial files of the output found.

    Attributes:
        found: The partial files of other runs, counted, the first few by path.
        error: The class name of the ``OSError`` that ended the look early, or None.
    """

    found: PathTally
    error: str | None = None


def search_leftovers(partials: Iterable[PurePath]) -> LeftoverSearch:
    """Count the partial files of other runs; an ``OSError`` ends the look, not the run.

    A directory that cannot be listed (one the user may write to but not read) costs only the
    notice its error is named in.

    Args:
        partials: The files, read one at a time; reading them may raise ``OSError``.

    Returns:
        What was found until the end or the error.
    """
    found = PathTally()
    try:
        for path in partials:
            found.add(str(path))
    except OSError as exc:
        return LeftoverSearch(found=found, error=type(exc).__name__)
    return LeftoverSearch(found=found)


def leftover_notice(output: str, search: LeftoverSearch) -> Notice | None:
    """Return the ``LEFTOVER_PARTIALS`` notice, or None when nothing was found and nothing failed.

    Args:
        output: The output the partial files belong to.
        search: What :func:`search_leftovers` returned.
    """
    found = search.found
    stopped = f"({search.error})" if search.error is not None else ""
    if not found.count:
        if not stopped:
            return None
        message = (
            f"the directory of output {safe_text(output)} could not be searched for partial files that "
            f"earlier runs left {stopped}"
        )
        return Notice(code=NoticeCode.LEFTOVER_PARTIALS, message=message)
    named = ", ".join(found.examples)
    rest = found.count - len(found.examples)
    more = f" and {rest} more" if rest else ""
    if found.count == 1:
        head = "1 partial file of this output lies beside it, left by a run that stopped"
        tail = "sysdelta never deletes it, remove it if no run is writing it"
    else:
        head = f"{found.count} partial files of this output lie beside it, left by runs that stopped"
        tail = "sysdelta never deletes them, remove each one no run is writing"
    message = f"{head} or written by a run still in progress: {named}{more}; {tail}"
    if stopped:
        message += f"; the directory could not be searched to the end {stopped}"
    return Notice(code=NoticeCode.LEFTOVER_PARTIALS, message=message)


__all__ = ["LeftoverSearch", "leftover_notice", "search_leftovers"]
