"""Counting the paths a warning reports while keeping only the first few.

Example:
    >>> PathTally().count
    0
"""

from __future__ import annotations

from typing import Final

from ..domain.paths import safe_text

#: How many paths a warning that counts paths names.
NAMED_EXAMPLES: Final = 3


class PathTally:
    """Counts paths a notice reports, keeping the first few.

    Memory stays bounded whatever the number of paths (mount points, leftover partial files):
    only :data:`NAMED_EXAMPLES` paths are kept.

    Example:
        >>> tally = PathTally()
        >>> for path in ("/a", "/b", "/c", "/d"):
        ...     tally.add(path)
        >>> tally.count, tally.examples
        (4, ('/a', '/b', '/c'))
    """

    def __init__(self) -> None:
        """Start with nothing counted."""
        self.count = 0
        self._examples: list[str] = []

    @property
    def examples(self) -> tuple[str, ...]:
        """The first paths reported, at most :data:`NAMED_EXAMPLES`."""
        return tuple(self._examples)

    def add(self, path: str) -> None:
        """Count one path.

        Args:
            path: The path as the caller spells it.
        """
        self.count += 1
        if len(self._examples) < NAMED_EXAMPLES:
            self._examples.append(safe_text(path))


__all__ = ["NAMED_EXAMPLES", "PathTally"]
