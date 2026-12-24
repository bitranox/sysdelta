"""The ``diff`` command: compare two snapshots and write every difference into a ``.sddiff`` file.

Contents:
    * :func:`cli_diff` - parse the command line, run ``diff_snapshots`` and report the summary.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import TYPE_CHECKING

import lib_log_rich.runtime
import rich_click as click

from sysdelta import __init__conf__
from sysdelta.adapters.config.settings import DiffSettings, load_diff_settings
from sysdelta.adapters.fs.roots import absolute_path
from sysdelta.application.models import DiffRequest
from sysdelta.domain.classify import summarise
from sysdelta.domain.enums import DiffCategory, IncludeGroup
from sysdelta.domain.errors import ConfigurationError, SysdeltaError
from sysdelta.domain.paths import safe_text

from .. import safe_console
from ..config_load import require_config
from ..constants import CLICK_CONTEXT_SETTINGS
from ..context import get_cli_context
from ..envelope import display_text, emit_failure, emit_success
from ..exit_codes import ExitCode
from ..output_path import output_path
from ..typed_click import argument, option

if TYPE_CHECKING:
    from sysdelta.application.models import DiffResult
    from sysdelta.composition import AppServices

logger = logging.getLogger(__name__)

_COMMAND = "diff"
#: The ``--include`` value that stands for every hidden group.
_ALL = "all"
#: The values ``--include`` accepts; ``show`` takes the same option.
INCLUDE_CHOICES = (*(group.value for group in IncludeGroup), _ALL)
#: Width of the category name in a human summary line.
_NAME_WIDTH = 13


def _load_settings(ctx: click.Context) -> DiffSettings:
    """The ``[diff]`` settings; a configuration that did not load or is invalid exits 78."""
    config = require_config(ctx, get_cli_context(ctx))
    try:
        return load_diff_settings(config)
    except ConfigurationError as exc:
        for line in str(exc).splitlines():
            safe_console.echo(f"Error: {display_text(line)}", err=True)
        ctx.exit(ExitCode.CONFIG_ERROR)


def _input(name: str, value: str) -> Path:
    """An input snapshot path made absolute; one that is not an existing file is a usage error."""
    path = Path(absolute_path(value))
    if not path.is_file():
        raise click.UsageError(f"{name} {display_text(value)}: {display_text(str(path))} is not a file")
    return path


def include_groups(values: tuple[str, ...]) -> frozenset[IncludeGroup]:
    """The ``--include`` values as groups; ``all`` stands for every group.

    Args:
        values: The ``--include`` values as given, each one of :data:`INCLUDE_CHOICES`.

    Returns:
        The hidden groups to show.

    Example:
        >>> sorted(group.value for group in include_groups(("all",)))
        ['noise', 'self', 'volatile']
    """
    if _ALL in values:
        return frozenset(IncludeGroup)
    return frozenset(IncludeGroup(value) for value in values)


def _summary(result: DiffResult, include: frozenset[IncludeGroup]) -> tuple[dict[str, int], dict[str, int]]:
    """Visible counts per category value and the totals of the hidden groups, both in enum order."""
    visible, hidden = summarise(result.tally, include=include)
    return (
        {category.value: count for category, count in visible.items()},
        {group.value: count for group, count in hidden.items()},
    )


def _data(result: DiffResult, include: frozenset[IncludeGroup]) -> dict[str, object]:
    """The ``data`` member of the ``--json`` envelope."""
    summary, hidden = _summary(result, include)
    roots = [
        {"label": root.label, "paired": root.paired, "not_comparable": list(root.not_comparable)}
        for root in result.roots
    ]
    return {
        "output": safe_text(str(result.output)),
        "changes": result.changes,
        "summary": summary,
        "hidden": hidden,
        "roots": roots,
    }


def _echo_human(result: DiffResult, include: frozenset[IncludeGroup]) -> None:
    summary, hidden = _summary(result, include)
    safe_console.echo(f"Diff written: {display_text(str(result.output))}")
    for category in DiffCategory:
        safe_console.echo(f"{category.value:<{_NAME_WIDTH}}{summary[category.value]}")
    self_count = hidden[IncludeGroup.SELF.value]
    noise_count = hidden[IncludeGroup.NOISE.value]
    volatile_count = hidden[IncludeGroup.VOLATILE.value]
    safe_console.echo(f"hidden: self {self_count}, noise {noise_count}, volatile {volatile_count}")


def _run(
    ctx: click.Context,
    request: DiffRequest,
    *,
    services: AppServices,
    include: frozenset[IncludeGroup],
    as_json: bool,
) -> None:
    """Run the use case and report its result; an operational failure exits 1."""
    try:
        result = services.diff_snapshots(request)
    except (SysdeltaError, OSError) as exc:
        # INFO: the Error: line reports the failure; a WARN record would repeat it at the default level.
        logger.info("Diff failed", extra={"error_type": type(exc).__name__})
        emit_failure(_COMMAND, exc, (), as_json=as_json)
        ctx.exit(ExitCode.GENERAL_ERROR)
    if not as_json:
        _echo_human(result, include)
    emit_success(_COMMAND, _data(result, include), result.notices, as_json=as_json)


@click.command("diff", context_settings=CLICK_CONTEXT_SETTINGS)
@argument("old", metavar="OLD")
@argument("new", metavar="NEW")
@option("-o", "--output", "output", required=True, metavar="FILE", help="The diff file to write.")
@option(
    "--include",
    "include",
    multiple=True,
    type=click.Choice(INCLUDE_CHOICES),
    help="Also count a hidden group in the summary (noise, volatile, self, or all); repeatable.",
)
@option("--force", is_flag=True, default=False, help="Replace an existing diff file.")
@option("--json", "as_json", is_flag=True, default=False, help="Print one JSON document instead of text.")
@click.pass_context
def cli_diff(
    ctx: click.Context,
    *,
    old: str,
    new: str,
    output: str,
    include: tuple[str, ...],
    force: bool,
    as_json: bool,
) -> None:
    """Compare snapshot OLD with snapshot NEW and write every difference to a diff file.

    The summary counts the changes per category; noise (only an access time, or only
    the last write of a registry key), volatile (cache and temp areas) and self (sysdelta's own
    files and the last run time Windows keeps of the program that ran it) are counted apart
    unless --include shows them. Exit codes: 0 written, 1 the diff could not be written, 2 a usage error, 78 an
    invalid configuration.

    \f
    Example:
        >>> from click.testing import CliRunner
        >>> from sysdelta.adapters.cli.root import cli
        >>> from sysdelta.composition import build_testing
        >>> result = CliRunner().invoke(cli, ["diff"], obj=build_testing)
        >>> result.exit_code
        2
        >>> "OLD" in result.stderr
        True
    """
    settings = _load_settings(ctx)
    services = get_cli_context(ctx).services
    request = DiffRequest(
        old=_input("OLD", old),
        new=_input("NEW", new),
        output=output_path(output),
        tool_version=__init__conf__.version,
        force=force,
        batch_rows=settings.batch_rows,
    )
    groups = include_groups(include)
    with lib_log_rich.runtime.bind(job_id="cli-diff", extra={"command": _COMMAND}):
        logger.info("Comparing snapshots")
        _run(ctx, request, services=services, include=groups, as_json=as_json)


__all__ = ["INCLUDE_CHOICES", "cli_diff", "include_groups"]
