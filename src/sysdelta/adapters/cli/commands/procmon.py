"""The ``procmon`` command: name the program behind each change of a diff, from Process Monitor logs.

Contents:
    * :func:`cli_procmon` - parse the command line, run ``explain_changes`` and report its result.
"""

from __future__ import annotations

import dataclasses
import logging
from contextlib import closing, nullcontext, suppress
from functools import partial
from itertools import islice
from typing import TYPE_CHECKING, Final

import lib_log_rich.runtime
import rich_click as click
from lib_cli_exit_tools.application.runner import is_gone_reader_error

from sysdelta import __init__conf__
from sysdelta.application.models import ProcmonRequest, RowQuery
from sysdelta.domain.errors import LogSelectionError, SysdeltaError
from sysdelta.domain.paths import safe_text

from .. import safe_console
from ..constants import CLICK_CONTEXT_SETTINGS
from ..context import get_cli_context
from ..envelope import display_text, emit_failure, emit_rows, emit_success
from ..exit_codes import ExitCode
from ..input_path import input_path
from ..output_path import output_path
from ..procmon_report import count_changes, echo_report
from ..typed_click import argument, option
from .diff import INCLUDE_CHOICES, include_groups

if TYPE_CHECKING:
    from pathlib import Path

    from sysdelta.application.models import ProcmonResult
    from sysdelta.application.ports import ProcmonView
    from sysdelta.composition import AppServices
    from sysdelta.domain.enums import IncludeGroup

logger = logging.getLogger(__name__)

_COMMAND = "procmon"
#: How many programs the JSON document lists; ``processes_total`` counts them all.
_LISTED_PROGRAMS: Final = 1000


@dataclasses.dataclass(slots=True, kw_only=True)
class _Reporting:
    """How the result is reported, and how far that got.

    Attributes:
        as_json: Whether stdout takes one JSON document.
        include: The hidden groups of changes to report.
        keeps_file: Whether the user named the result file.
        writing: Whether the report is being written, so that an error can come from its reader.
        begun: Whether the JSON document has begun, so that nothing else may follow it on stdout.
    """

    as_json: bool
    include: frozenset[IncludeGroup]
    keeps_file: bool
    writing: bool = False
    begun: bool = False


def _tell_progress(events_read: int, *, show: bool) -> None:
    """Log how many events were read, and with *show* write it to stderr as well."""
    logger.info("Reading the logs", extra={"events_read": events_read})
    if show:
        # The terminal can be closed while the logs are read; that must not end the run.
        with suppress(OSError):
            safe_console.echo(f"Reading the logs: {events_read} events read", err=True)


def _head(view: ProcmonView, result: ProcmonResult, reporting: _Reporting) -> dict[str, object]:
    """The ``data`` members before ``rows``."""
    counts = count_changes(result, reporting.include)
    programs = view.programs(reporting.include)
    listed = [dataclasses.asdict(program) for program in islice(programs, _LISTED_PROGRAMS)]
    return {
        "kind": view.kind.value,
        "output": safe_text(str(result.output)) if reporting.keeps_file else None,
        "summary": {
            category.value: {answer.value: count for answer, count in explained.items()}
            for category, explained in counts.visible.items()
        },
        "hidden": {group.value: count for group, count in counts.hidden.items()},
        "events": dataclasses.asdict(result.events),
        "user_sid": result.user_sid,
        "processes": listed,
        "processes_total": len(listed) + sum(1 for _ in programs),
    }


def _report(view: ProcmonView, result: ProcmonResult, reporting: _Reporting) -> None:
    if reporting.as_json:
        head = _head(view, result, reporting)
        reporting.begun = True
        emit_rows(_COMMAND, head, view.rows(RowQuery(include=reporting.include)), result.notices)
        return
    echo_report(view, result, include=reporting.include)
    if reporting.keeps_file:
        safe_console.echo(f"Result written: {display_text(str(result.output))}")
    emit_success(_COMMAND, {}, result.notices, as_json=False)


def _explain(
    services: AppServices, request: partial[ProcmonRequest], output: Path | None, reporting: _Reporting
) -> None:
    """Write the result to *output*, or to a private file that is gone afterwards, and report it."""
    # A log of millions of events takes minutes; a script that reads stderr wants no such lines.
    progress = partial(_tell_progress, show=not reporting.as_json and safe_console.err_is_terminal())
    with services.scratch_output() if output is None else nullcontext(output) as path:
        result = services.explain_changes(request(output=path), progress=progress)
        # Closed before the private file is deleted: Windows deletes no open file.
        with closing(services.open_procmon_result(result.output)) as view:
            reporting.writing = True
            _report(view, result, reporting)


@click.command("procmon", context_settings=CLICK_CONTEXT_SETTINGS)
@argument("diff", metavar="DIFF")
@argument("logs", metavar="LOG...", nargs=-1, required=True)
@option(
    "-o",
    "--output",
    "output",
    default=None,
    metavar="FILE",
    help="Keep the result in FILE. It holds command lines, which can hold passwords.",
)
@option("--force", is_flag=True, default=False, help="Replace an existing result file.")
@option("--all-events", is_flag=True, default=False, help="Also list reads and failed attempts.")
@option(
    "--user",
    "user_sid",
    default=None,
    metavar="SID",
    help="The user whose registry the log calls HKCU; by default the log and the diff tell.",
)
@option(
    "--include",
    "include",
    multiple=True,
    type=click.Choice(INCLUDE_CHOICES),
    help="Also report a hidden group of changes (noise, volatile, self, or all); repeatable.",
)
@option("--json", "as_json", is_flag=True, default=False, help="Print one JSON document instead of text.")
@click.pass_context
def cli_procmon(
    ctx: click.Context,
    *,
    diff: str,
    logs: tuple[str, ...],
    output: str | None,
    force: bool,
    all_events: bool,
    user_sid: str | None,
    include: tuple[str, ...],
    as_json: bool,
) -> None:
    """Name the program behind each change of DIFF, from Process Monitor logs of the time between.

    Each LOG is a file that Process Monitor saved as PML or CSV; several are parts of one
    recording, all in the same format. Several CSV logs are read in the order given, so give them
    in the order they were recorded; PML logs are put in order by their times. DIFF is not
    changed. The report lists each change with the programs that made it, then the changes the
    logs do not explain, the programs and the counts.

    The report and the result hold command lines, which can hold passwords; mind who can read a
    file the report is redirected to. Without -o the result is kept in a private file of the
    user's cache folder and deleted at the end; with -o it stays in FILE, which show and export
    read. Noise, volatile and self are left out of the report unless --include names them. Exit
    codes: 0 reported, 1 a file cannot be read or written, 2 a usage error.

    \f
    Example:
        >>> from click.testing import CliRunner
        >>> from sysdelta.adapters.cli.root import cli
        >>> from sysdelta.composition import build_testing
        >>> result = CliRunner().invoke(cli, ["procmon"], obj=build_testing)
        >>> result.exit_code
        2
        >>> "DIFF" in result.stderr
        True
    """
    if force and output is None:
        raise click.UsageError("--force replaces a result file, so it needs -o FILE")
    request = partial(
        ProcmonRequest,
        diff=input_path("DIFF", diff),
        logs=tuple(input_path("LOG", log) for log in logs),
        tool_version=__init__conf__.version,
        user_sid=user_sid,
        all_events=all_events,
        force=force,
    )
    result_file = None if output is None else output_path(output)
    reporting = _Reporting(as_json=as_json, include=include_groups(include), keeps_file=result_file is not None)
    with lib_log_rich.runtime.bind(job_id="cli-procmon", extra={"command": _COMMAND}):
        logger.info("Explaining changes")
        try:
            _explain(get_cli_context(ctx).services, request, result_file, reporting)
        except LogSelectionError as exc:
            raise click.UsageError(display_text(str(exc))) from exc
        except (SysdeltaError, OSError) as exc:
            if reporting.writing and isinstance(exc, OSError) and is_gone_reader_error(exc):
                raise  # Nobody reads on: main() ends that quietly, it is no failure.
            # INFO: the Error: line reports the failure; a WARN record would repeat it at the default level.
            logger.info("Procmon failed", extra={"error_type": type(exc).__name__})
            emit_failure(_COMMAND, exc, (), as_json=as_json and not reporting.begun)
            ctx.exit(ExitCode.GENERAL_ERROR)


__all__ = ["cli_procmon"]
