"""The ``show`` command: list the rows of a store file, filtered and limited.

Contents:
    * :func:`cli_show` - parse the command line, open the store and print its rows.

The kind of the file, a snapshot, a diff or a result of ``procmon``, is read from the file itself.
Rows are read twice from the store: once to count the rows that pass the filters (the ``total``),
then to print them up to ``--limit``; neither pass holds more than one row in memory. No
configuration is read.
"""

from __future__ import annotations

import logging
from itertools import islice
from pathlib import Path
from typing import TYPE_CHECKING, Final, NoReturn, assert_never, cast

import lib_log_rich.runtime
import rich_click as click

from sysdelta.adapters.fs.roots import absolute_path
from sysdelta.application.models import RowQuery
from sysdelta.domain.enums import DiffCategory, StoreKind
from sysdelta.domain.errors import SysdeltaError

from .. import safe_console
from ..constants import CLICK_CONTEXT_SETTINGS
from ..context import get_cli_context
from ..envelope import display_text, emit_failure, emit_rows
from ..exit_codes import ExitCode
from ..typed_click import argument, option
from .diff import INCLUDE_CHOICES, include_groups

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping

    from sysdelta.application.ports import StoreView
    from sysdelta.composition import AppServices

logger = logging.getLogger(__name__)

_COMMAND = "show"


def _text(value: object) -> str:
    return value if isinstance(value, str) else str(value)


#: What Windows calls the value of a key that has no name.
_DEFAULT_VALUE: Final = "(Default)"


def _changed(value: object) -> list[str]:
    """The ``changed`` names of a diff row; a row from the view always holds a list of text."""
    if not isinstance(value, list):
        return []
    # The view decodes ``changed`` into a list of str.
    return [_text(item) for item in cast("list[object]", value)]


def _change(row: Mapping[str, object]) -> str:
    """What a diff row says changed, and where an entry was before."""
    text = ""
    changed = _changed(row["changed"])
    if changed:
        text += f" [{display_text(','.join(changed))}]"
    if row["old_rel_path"] is not None:
        text += f" (was {display_text(_text(row['old_rel_path']))})"
    return text


def _cause(row: Mapping[str, object]) -> str:
    """Who made the change of a row of a ``procmon`` result."""
    if row["process"] is None:
        return " <- not explained"
    pid = "" if row["pid"] is None else f" ({row['pid']})"
    did = f"{display_text(_text(row['operation']))} x{row['events']} [{display_text(_text(row['effect']))}]"
    text = f" <- {display_text(_text(row['process']))}{pid} {did}"
    if row["earlier"] == 1:
        text += " earlier"
    if row["via"] is not None:
        text += f" via {display_text(_text(row['via']))}"
    return text


def _line(kind: StoreKind, row: Mapping[str, object]) -> str:
    """The human line of one row, every text of the file escaped for the terminal."""
    path = display_text(_text(row["path"]))
    if row["value_name"] is not None:
        path += f" {display_text(_text(row['value_name']) or _DEFAULT_VALUE)}"
    match kind:
        case StoreKind.SNAPSHOT:
            return f"{display_text(_text(row['kind']))} {path}"
        case StoreKind.DIFF:
            return f"{display_text(_text(row['category']))} {path}{_change(row)}"
        case StoreKind.PROCMON:
            return f"{display_text(_text(row['category']))} {path}{_cause(row)}"
        case _:
            assert_never(kind)


def _refuse_options(kind: StoreKind, query: RowQuery) -> None:
    """A filter for another kind of file is a usage error that names the kind of this one."""
    of_changes = (("--category", bool(query.categories)), ("--include", bool(query.include)))
    of_causes = (("--process", query.process is not None), ("--unexplained", query.unexplained))
    match kind:
        case StoreKind.PROCMON:
            return
        case StoreKind.DIFF:
            this_file = "a diff"
        case StoreKind.SNAPSHOT:
            this_file = "a snapshot"
            _refuse_given(of_changes, where="a result of procmon or a diff", this_file=this_file)
        case _:
            assert_never(kind)
    _refuse_given(of_causes, where="a result of procmon", this_file=this_file)


def _refuse_given(options: tuple[tuple[str, bool], ...], *, where: str, this_file: str) -> None:
    for name, given in options:
        if given:
            raise click.UsageError(f"{name} applies to {where} only; this file is {this_file}")


def _count(view: StoreView, query: RowQuery) -> int:
    return sum(1 for _ in view.rows(query))


def _echo_human(kind: StoreKind, rows: Iterator[Mapping[str, object]], *, shown: int, total: int) -> None:
    for row in rows:
        safe_console.echo(_line(kind, row))
    safe_console.echo(f"{shown} of {total} rows")


def _fail(ctx: click.Context, error: Exception, *, as_json: bool) -> NoReturn:
    """Report *error* and exit 1; *as_json* False once the JSON document has begun."""
    # INFO: the Error: line reports the failure; a WARN record would repeat it at the default level.
    logger.info("Show failed", extra={"error_type": type(error).__name__})
    emit_failure(_COMMAND, error, (), as_json=as_json)
    ctx.exit(ExitCode.GENERAL_ERROR)


def _list(ctx: click.Context, view: StoreView, query: RowQuery, *, limit: int | None, as_json: bool) -> None:
    """Count the rows *query* keeps, then print up to *limit* of them."""
    try:
        total = _count(view, query)
    except (SysdeltaError, OSError) as exc:
        _fail(ctx, exc, as_json=as_json)
    shown = total if limit is None else min(total, limit)
    rows = islice(view.rows(query), shown)
    try:
        if as_json:
            head = {"kind": view.kind.value, "total": total, "shown": shown}
            emit_rows(_COMMAND, head, rows, ())
        else:
            _echo_human(view.kind, rows, shown=shown, total=total)
    except (SysdeltaError, OSError) as exc:
        # Output has begun, so the failure goes to stderr whatever --json says.
        _fail(ctx, exc, as_json=False)


def _open(ctx: click.Context, services: AppServices, path: Path, *, as_json: bool) -> StoreView:
    try:
        return services.open_store(path)
    except (SysdeltaError, OSError) as exc:
        _fail(ctx, exc, as_json=as_json)


@click.command("show", context_settings=CLICK_CONTEXT_SETTINGS)
@argument("file", metavar="FILE", type=click.Path(exists=True, dir_okay=False))
@option(
    "--category",
    "categories",
    multiple=True,
    type=click.Choice([category.value for category in DiffCategory]),
    help="Show only changes of this category; repeatable.",
)
@option("--path", "path_glob", metavar="GLOB", default=None, help="Show only rows whose path matches GLOB.")
@option("--limit", type=click.IntRange(min=1), default=None, help="Show at most N rows.")
@option(
    "--include",
    "include",
    multiple=True,
    type=click.Choice(INCLUDE_CHOICES),
    help="Also show a hidden group of changes (noise, volatile, self, or all); repeatable.",
)
@option(
    "--process",
    "process",
    metavar="NAME",
    default=None,
    help="Show only what the program NAME did, such as app.exe; case does not matter.",
)
@option("--unexplained", is_flag=True, default=False, help="Show only changes the log does not explain.")
@option("--json", "as_json", is_flag=True, default=False, help="Print one JSON document instead of text.")
@click.pass_context
def cli_show(
    ctx: click.Context,
    *,
    file: str,
    categories: tuple[str, ...],
    path_glob: str | None,
    limit: int | None,
    include: tuple[str, ...],
    process: str | None,
    unexplained: bool,
    as_json: bool,
) -> None:
    """List the rows of FILE, a snapshot, a diff or a result of procmon, one line per row.

    A result of procmon has one line per change and program that made it. A diff and a result
    hide noise (only an access time, or only the last write of a registry key), volatile (cache
    and temp areas) and self (sysdelta's own files and the last run time Windows keeps of the
    program that ran it) unless --include shows them. --category and --include apply to a diff
    or a result only, --process and --unexplained to a result only. --path matches the full
    path, with * crossing directories. The last line counts the rows shown and the rows that
    pass the filters. Exit codes: 0 listed, 1 the file is not a readable sysdelta store, 2 a
    usage error.

    \f
    Example:
        >>> from click.testing import CliRunner
        >>> from sysdelta.adapters.cli.root import cli
        >>> from sysdelta.composition import build_testing
        >>> result = CliRunner().invoke(cli, ["show"], obj=build_testing)
        >>> result.exit_code
        2
        >>> "FILE" in result.stderr
        True
    """
    services = get_cli_context(ctx).services
    path = Path(absolute_path(file))
    query = RowQuery(
        categories=frozenset(DiffCategory(value) for value in categories),
        path_glob=path_glob,
        include=include_groups(include),
        process=process,
        unexplained=unexplained,
    )
    with lib_log_rich.runtime.bind(job_id="cli-show", extra={"command": _COMMAND}):
        logger.info("Showing a store")
        view = _open(ctx, services, path, as_json=as_json)
        try:
            _refuse_options(view.kind, query)
            _list(ctx, view, query, limit=limit, as_json=as_json)
        finally:
            view.close()


__all__ = ["cli_show"]
