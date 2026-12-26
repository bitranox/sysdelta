"""The ``-o/--output`` value of ``snap``, ``diff``, ``export`` and ``procmon``, checked and made absolute.

Contents:
    * :func:`output_path` - the output file a command writes; an empty value is a usage error.
"""

from __future__ import annotations

from pathlib import Path

import rich_click as click

from sysdelta.adapters.fs.roots import absolute_path


def output_path(value: str) -> Path:
    """Return the ``-o/--output`` *value* as an absolute path.

    ``os.path.abspath("")`` is the working directory, so an empty value (an unset shell
    variable) would reach the store as that directory and be refused there as "the output path
    is a directory" with exit 1, naming a path the user never gave. It is refused here, before
    anything is read or written, as the usage error it is.

    Args:
        value: The option's value as given on the command line.

    Returns:
        *value* made absolute (:func:`~sysdelta.adapters.fs.roots.absolute_path`).

    Raises:
        click.UsageError: *value* is empty (exit 2).

    Example:
        >>> output_path("out.sdsnap").is_absolute()
        True
        >>> try:
        ...     output_path("")
        ... except click.UsageError as exc:
        ...     print(exc.message)
        -o/--output "": the path is empty
    """
    if not value:
        raise click.UsageError('-o/--output "": the path is empty')
    return Path(absolute_path(value))


__all__ = ["output_path"]
