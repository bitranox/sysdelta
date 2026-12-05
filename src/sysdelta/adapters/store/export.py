r"""Write every row of a snapshot or a diff store to a CSV or JSON Lines file.

The rows come from :func:`~sysdelta.adapters.store.view.open_store` with
``RowQuery(all_rows=True)``: every row, hidden diff groups included, in the store's own order,
streamed one at a time from the view into the file. The columns are ``SNAPSHOT_COLUMNS`` or
``DIFF_COLUMNS``; kept text content is not among them, so it is never written.

CSV is ``utf-8-sig`` (a byte order mark first), written by :mod:`csv` in its default dialect,
so records end with ``\r\n``; the header holds the column names, None is an empty field and
``changed`` is its names joined with ``;``. A value of a text column that begins with ``=``,
``+``, ``-``, ``@``, a tab or a carriage return gets a leading ``'``, so a spreadsheet does not
run it as a formula; numbers are never prefixed. JSON Lines is ``utf-8`` without a byte order
mark, one object per line ending in ``\n``, keys in column order, non-ASCII written as itself.

The file is written to ``<output>.partial``, private to its owner on POSIX (it can hold file
names and ACLs of the whole system), and renamed onto the output only when complete; on any
failure the partial file is removed.

Example:
    >>> _csv_field("rel_path", "=cmd"), _csv_field("mtime_ns", -5), _csv_field("changed", ["a", "b"])
    ("'=cmd", '-5', 'a;b')
"""

from __future__ import annotations

import contextlib
import csv
import json
from typing import TYPE_CHECKING, Final, assert_never, cast

from ...application.models import DIFF_COLUMNS, SNAPSHOT_COLUMNS, ExportResult, RowQuery
from ...domain.enums import ExportFormat, StoreKind
from ...domain.errors import StoreAccessError
from .connection import make_private, prepare_output
from .snapshot import PARTIAL_SUFFIX
from .view import open_store

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping
    from pathlib import Path
    from typing import TextIO

    from ...application.ports import StoreView

#: The columns whose text a spreadsheet could run as a formula; numeric columns are not here.
_TEXT_COLUMNS: Final = frozenset({"root", "path", "rel_path", "link_target", "owner", "group", "acl_text", "error"})
#: First characters that make a spreadsheet read a cell as a formula.
_FORMULA_STARTS: Final = ("=", "+", "-", "@", "\t", "\r")
#: Joins the field names of ``changed`` in a CSV field.
_CHANGED_SEPARATOR: Final = ";"
#: Mode of the partial file when it is created, before :func:`make_private` pins it.
_CREATE_MODE: Final = 0o600


def _csv_field(column: str, value: object) -> str:
    """*value* of *column* as one CSV field."""
    if value is None:
        return ""
    if isinstance(value, list):
        # The view decodes ``changed`` into a list of str.
        return _CHANGED_SEPARATOR.join(str(item) for item in cast("list[object]", value))
    text = value if isinstance(value, str) else str(value)
    if column in _TEXT_COLUMNS and text.startswith(_FORMULA_STARTS):
        return "'" + text
    return text


def _write_csv(handle: TextIO, columns: tuple[str, ...], rows: Iterator[Mapping[str, object]]) -> int:
    """Write the header and every row of *rows*; return the number of rows."""
    writer = csv.writer(handle)
    writer.writerow(columns)
    count = 0
    for row in rows:
        writer.writerow([_csv_field(column, row[column]) for column in columns])
        count += 1
    return count


def _write_jsonl(handle: TextIO, columns: tuple[str, ...], rows: Iterator[Mapping[str, object]]) -> int:
    """Write every row of *rows* as one JSON object per line; return the number of rows."""
    count = 0
    for row in rows:
        handle.write(json.dumps({column: row[column] for column in columns}, ensure_ascii=False) + "\n")
        count += 1
    return count


def _columns(kind: StoreKind) -> tuple[str, ...]:
    if kind is StoreKind.SNAPSHOT:
        return SNAPSHOT_COLUMNS
    return DIFF_COLUMNS


def _write(partial: Path, view: StoreView, fmt: ExportFormat) -> int:
    """Create *partial* privately and write every row of *view* into it in *fmt*."""
    columns = _columns(view.kind)
    rows = view.rows(RowQuery(all_rows=True))
    partial.touch(mode=_CREATE_MODE, exist_ok=False)
    make_private(partial)
    if fmt is ExportFormat.CSV:
        with partial.open("w", encoding="utf-8-sig", newline="") as handle:
            return _write_csv(handle, columns, rows)
    if fmt is ExportFormat.JSONL:
        # newline="" keeps "\n" as the line end on every OS.
        with partial.open("w", encoding="utf-8", newline="") as handle:
            return _write_jsonl(handle, columns, rows)
    assert_never(fmt)


def _refuse_the_source_as_output(source: Path, output: Path) -> None:
    """Refuse an output that is the source: replacing it would destroy the store being read."""
    try:
        same = output.samefile(source)
    except FileNotFoundError:
        return
    except OSError as exc:
        raise StoreAccessError(f"{output}: cannot inspect the output path: {exc}") from exc
    if same:
        raise StoreAccessError(f"{output}: the output path is the input store")


def _write_output(output: Path, view: StoreView, fmt: ExportFormat) -> int:
    """Write to ``<output>.partial`` and rename it onto *output*; nothing is left on failure."""
    partial = output.with_name(output.name + PARTIAL_SUFFIX)
    try:
        try:
            rows = _write(partial, view, fmt)
        except OSError as exc:
            raise StoreAccessError(f"{output}: cannot write the export: {exc}") from exc
        try:
            partial.replace(output)
        except OSError as exc:
            raise StoreAccessError(f"{output}: cannot put the export in place: {exc}") from exc
    except BaseException:
        with contextlib.suppress(OSError):
            partial.unlink(missing_ok=True)
        raise
    return rows


def export_store(source: Path, output: Path, *, fmt: ExportFormat, force: bool) -> ExportResult:
    """Write every row of the store at *source* to *output* in *fmt*.

    Args:
        source: Absolute path of a snapshot or a diff store.
        output: Absolute path of the file to write.
        fmt: CSV or JSON Lines.
        force: Replace an existing regular file at *output*.

    Returns:
        The output path, the store's kind, the format and the number of rows written.

    Raises:
        StoreFormatError: *source* is not a sysdelta store or holds an invalid row.
        SchemaVersionError: The store's schema version is not supported.
        OutputExistsError: *output* exists and *force* is not set.
        StoreAccessError: *source* cannot be read, or *output* is a directory, not a regular
            file, the source itself, or cannot be written.
    """
    _refuse_the_source_as_output(source, output)
    prepare_output(output, output.with_name(output.name + PARTIAL_SUFFIX), force=force)
    view = open_store(source)
    try:
        kind = view.kind
        rows = _write_output(output, view, fmt)
    finally:
        view.close()
    return ExportResult(output=output, kind=kind, fmt=fmt, rows=rows)


__all__ = ["export_store"]
