"""The ``export`` command: write every row of a store file to a CSV or JSON Lines file.

Contents:
    * :func:`cli_export` - parse the command line, run ``export_store`` and report the row count.

The kind of the file, a snapshot, a diff or a result of ``procmon``, is read from the file itself.
Every row is written, the hidden groups of changes included; the ``category``, ``noise`` and
``volatile`` columns let a reader filter. No configuration is read.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import TYPE_CHECKING

import lib_log_rich.runtime
import rich_click as click

from sysdelta.adapters.fs.roots import absolute_path
from sysdelta.domain.enums import ExportFormat
from sysdelta.domain.errors import SysdeltaError
from sysdelta.domain.paths import safe_text

from .. import safe_console
from ..constants import CLICK_CONTEXT_SETTINGS
from ..context import get_cli_context
from ..envelope import display_text, emit_failure, emit_success
from ..exit_codes import ExitCode
from ..output_path import output_path
from ..typed_click import argument, option

if TYPE_CHECKING:
    from sysdelta.application.models import ExportResult
    from sysdelta.composition import AppServices

logger = logging.getLogger(__name__)

_COMMAND = "export"


def _data(result: ExportResult) -> dict[str, object]:
    """The ``data`` member of the ``--json`` envelope."""
    return {
        "output": safe_text(str(result.output)),
        "format": result.fmt.value,
        "kind": result.kind.value,
        "rows": result.rows,
    }


def _run(
    ctx: click.Context,
    services: AppServices,
    *,
    source: Path,
    output: Path,
    fmt: ExportFormat,
    force: bool,
    as_json: bool,
) -> None:
    """Run the export and report its result; an operational failure exits 1."""
    try:
        result = services.export_store(source, output, fmt=fmt, force=force)
    except (SysdeltaError, OSError) as exc:
        # INFO: the Error: line reports the failure; a WARN record would repeat it at the default level.
        logger.info("Export failed", extra={"error_type": type(exc).__name__})
        emit_failure(_COMMAND, exc, (), as_json=as_json)
        ctx.exit(ExitCode.GENERAL_ERROR)
    if not as_json:
        safe_console.echo(f"Exported {result.rows} rows to {display_text(str(result.output))}")
    emit_success(_COMMAND, _data(result), (), as_json=as_json)


@click.command("export", context_settings=CLICK_CONTEXT_SETTINGS)
@argument("file", metavar="FILE", type=click.Path(exists=True, dir_okay=False))
@option(
    "--format",
    "fmt",
    required=True,
    type=click.Choice([fmt.value for fmt in ExportFormat]),
    help="The file format: csv (UTF-8 with a byte order mark) or jsonl (one JSON object per line).",
)
@option("-o", "--output", "output", required=True, metavar="OUT", help="The file to write.")
@option("--force", is_flag=True, default=False, help="Replace an existing output file.")
@option("--json", "as_json", is_flag=True, default=False, help="Print one JSON document instead of text.")
@click.pass_context
def cli_export(ctx: click.Context, *, file: str, fmt: str, output: str, force: bool, as_json: bool) -> None:
    """Write every row of FILE, a snapshot, a diff or a result of procmon, to OUT as CSV or JSON Lines.

    Every row is written, the hidden groups of changes (noise, volatile, self) included. In CSV a
    text value that a spreadsheet would run as a formula starts with a ' and the changed
    fields are joined with ;. Kept text content is never exported. Exit codes: 0 written,
    1 the file is not a readable sysdelta store or OUT cannot be written, 2 a usage error.

    \f
    Example:
        >>> from click.testing import CliRunner
        >>> from sysdelta.adapters.cli.root import cli
        >>> from sysdelta.composition import build_testing
        >>> result = CliRunner().invoke(cli, ["export"], obj=build_testing)
        >>> result.exit_code
        2
        >>> "FILE" in result.stderr
        True
    """
    services = get_cli_context(ctx).services
    source = Path(absolute_path(file))
    target = output_path(output)
    with lib_log_rich.runtime.bind(job_id="cli-export", extra={"command": _COMMAND}):
        logger.info("Exporting a store")
        _run(ctx, services, source=source, output=target, fmt=ExportFormat(fmt), force=force, as_json=as_json)


__all__ = ["cli_export"]
