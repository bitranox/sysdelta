"""The path of a file a command reads, made absolute and checked.

Contents:
    * :func:`input_path` - an input file; one that is not an existing file is a usage error.
"""

from __future__ import annotations

from pathlib import Path

import rich_click as click

from sysdelta.adapters.fs.roots import absolute_path

from .envelope import display_text


def input_path(name: str, value: str) -> Path:
    """Return the input file *value* as an absolute path.

    Args:
        name: The name of the argument, for the message.
        value: The argument as given on the command line.

    Raises:
        click.UsageError: *value* is not an existing file (exit 2).
    """
    path = Path(absolute_path(value))
    if not path.is_file():
        raise click.UsageError(f"{name} {display_text(value)}: {display_text(str(path))} is not a file")
    return path


__all__ = ["input_path"]
