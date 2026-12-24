r"""The registry options of ``snap``: which registry a command line asks for.

Contents:
    * :class:`RegistryArguments` - the options as click parsed them.
    * :func:`registry_request` - check them and build the request.
"""

from __future__ import annotations

from dataclasses import dataclass

import rich_click as click

from sysdelta.adapters.fs.roots import absolute_path
from sysdelta.application.models import HiveRequest, RegistryRequest
from sysdelta.domain.paths import printable

from .envelope import display_text


@dataclass(frozen=True, slots=True, kw_only=True)
class RegistryArguments:
    """The registry options of one command line.

    Attributes:
        live: ``--registry``.
        protected_hives: ``--protected-hives``.
        hives: The values of ``--hive``.
        windows_root: The value of ``--windows-root``; None when it is not given.
    """

    live: bool = False
    protected_hives: bool = False
    hives: tuple[str, ...] = ()
    windows_root: str | None = None


def _hive_request(value: str) -> HiveRequest:
    """Split ``NAME=FILE`` at the first ``=``: a registry name can hold a backslash, a file name an ``=``."""
    label, _, path = value.partition("=")
    if not label or not path:
        raise click.UsageError(f"--hive {display_text(value)}: give it as NAME=FILE")
    if printable(label) != label:
        raise click.UsageError(f"--hive {display_text(value)}: the name holds control characters")
    return HiveRequest(label=label, path=absolute_path(path))


def registry_request(arguments: RegistryArguments, *, keep_data_max_bytes: int) -> RegistryRequest | None:
    r"""Check the registry options and build the request.

    Args:
        arguments: The options as given.
        keep_data_max_bytes: The configured limit of the value data a snapshot keeps.

    Returns:
        The request; None when no option asks for a registry.

    Raises:
        click.UsageError: The options contradict each other or a value cannot be used.

    Example:
        >>> request = registry_request(RegistryArguments(hives=("HKLM\\SOFTWARE=/opt/a=b",)), keep_data_max_bytes=0)
        >>> request is not None and request.hives[0].label
        'HKLM\\SOFTWARE'
        >>> registry_request(RegistryArguments(), keep_data_max_bytes=0) is None
        True
    """
    sources = (arguments.live, bool(arguments.hives), arguments.windows_root is not None)
    if sum(sources) > 1:
        raise click.UsageError("--registry, --hive and --windows-root exclude each other")
    if arguments.protected_hives and not arguments.live:
        raise click.UsageError("--protected-hives needs --registry")
    if not any(sources):
        return None
    if arguments.windows_root == "":
        # The empty path is the working directory, so an unset shell variable would read that one.
        raise click.UsageError('--windows-root "": the path is empty')
    return RegistryRequest(
        live=arguments.live,
        protected_hives=arguments.protected_hives,
        hives=tuple(_hive_request(value) for value in arguments.hives),
        windows_root=None if arguments.windows_root is None else absolute_path(arguments.windows_root),
        keep_data_max_bytes=keep_data_max_bytes,
    )


__all__ = ["RegistryArguments", "registry_request"]
