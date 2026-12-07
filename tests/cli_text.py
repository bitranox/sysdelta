"""Read CLI error text that rich-click draws inside a box.

rich-click draws a usage error in a box that wraps at the terminal width. A long temporary path
moves the line breaks from machine to machine, and a path longer than one line is split in the
middle of a name (``missing.s`` / ``dsnap``), so a plain substring test on ``result.stderr``
passes on one machine and fails on another.
"""

from __future__ import annotations

__all__ = ["flat", "squeezed"]

_BOX_DRAWING_FIRST = 0x2500
_BOX_DRAWING_LAST = 0x257F


def _unboxed(text: str) -> str:
    return "".join(" " if _BOX_DRAWING_FIRST <= ord(char) <= _BOX_DRAWING_LAST else char for char in text)


def flat(text: str) -> str:
    """Return the text without box characters, its whitespace collapsed to single spaces.

    Use it for a phrase: words keep their spaces, so ``"is not a directory"`` still matches when
    the box broke the line between two of its words.

    Examples:
        >>> bar = chr(0x2502)
        >>> flat(f"{bar} is not a  {bar}\\n{bar} directory {bar}")
        'is not a directory'
    """
    return " ".join(_unboxed(text).split())


def squeezed(text: str) -> str:
    """Return the text without box characters and without any whitespace.

    Use it for a token that holds no space, such as a file name: the box can split it in the
    middle, which ``flat`` would turn into two words.

    Examples:
        >>> bar = chr(0x2502)
        >>> squeezed(f"{bar} /tmp/x/missing.s {bar}\\n{bar} dsnap' does not exist {bar}")
        "/tmp/x/missing.sdsnap'doesnotexist"
    """
    return "".join(_unboxed(text).split())
