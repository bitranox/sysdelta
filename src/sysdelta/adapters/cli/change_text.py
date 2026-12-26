"""How ``show`` and ``procmon`` write a change and what a program did to it, every text safe for a terminal.

Contents:
    * :func:`cell_text` - a cell of a row, escaped.
    * :func:`place` - the path of a change, with the name of a registry value.
    * :func:`program_name` - a program with its process id.
    * :func:`seen_act` - what a program did, in the few words of one line.
    * :func:`how_it_led_there` - the rest of such a line: how the act concerns the change.
    * :func:`user_line` - the user a result takes for the log's ``HKCU``.
    * :data:`NOT_EXPLAINED` - what stands behind a change no program is known to have made.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from .envelope import display_text

if TYPE_CHECKING:
    from collections.abc import Mapping

#: What Windows calls the value of a key that has no name.
_DEFAULT_VALUE: Final = "(Default)"
NOT_EXPLAINED: Final = " <- not explained"


def cell_text(value: object) -> str:
    """Return the cell *value* as text that is safe on a terminal."""
    return display_text(value if isinstance(value, str) else str(value))


def place(row: Mapping[str, object]) -> str:
    """Return where the change of *row* is: its path, and the name of the registry value if it is one.

    Example:
        >>> place({"path": "HKU\\\\K", "value_name": ""})
        'HKU\\\\K (Default)'
    """
    path = cell_text(row["path"])
    return path if row["value_name"] is None else f"{path} {cell_text(row['value_name'] or _DEFAULT_VALUE)}"


def program_name(name: object, pid: object) -> str:
    """Return the program *name* with its process id, which a log need not hold.

    Example:
        >>> program_name("app.exe", 100), program_name("app.exe", None)
        ('app.exe (100)', 'app.exe')
    """
    return cell_text(name) if pid is None else f"{cell_text(name)} ({pid})"


def how_it_led_there(row: Mapping[str, object]) -> str:
    """Return whether the act of *row* came before a later one, and by which rename it concerns the change."""
    text = " earlier" if row["earlier"] == 1 else ""
    return text if row["via"] is None else f"{text} via {cell_text(row['via'])}"


def seen_act(row: Mapping[str, object]) -> str:
    """Return what the program of *row* did, how often, and what that does to a file or key."""
    did = f"{cell_text(row['operation'])} x{row['events']} [{cell_text(row['effect'])}]"
    return f"{program_name(row['process'], row['pid'])} {did}{how_it_led_there(row)}"


def user_line(user_sid: str | None) -> str:
    """Return the line that says which user the log's ``HKCU`` was taken for.

    Example:
        >>> user_line("S-1-5-21-1-2-3-1001"), user_line(None)
        ('user: S-1-5-21-1-2-3-1001', 'user: not known')
    """
    return f"user: {'not known' if user_sid is None else cell_text(user_sid)}"


__all__ = ["NOT_EXPLAINED", "cell_text", "how_it_led_there", "place", "program_name", "seen_act", "user_line"]
