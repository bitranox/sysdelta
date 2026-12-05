"""The result envelope the snapshot commands share: one JSON document, or warning and error lines.

With ``--json`` nothing but the envelope reaches stdout, one document followed by a newline:

- success: ``{"ok": true, "command", "data", "warnings": [{"code", "message"}]}``
- failure: ``{"ok": false, "command", "error": {"type", "message"}, "warnings"}``

Without ``--json`` each warning is one ``Warning: <message>`` line on stderr and a failure is
one ``Error: <message>`` line on stderr; each command prints its own human result on stdout.
Control characters in those lines are escaped (:func:`~sysdelta.domain.paths.printable`), since a
message can carry a file name.

Example:
    >>> from click.testing import CliRunner
    >>> import rich_click as click
    >>> @click.command()
    ... def demo() -> None:
    ...     emit_success("demo", {"n": 1}, [], as_json=True)
    >>> CliRunner().invoke(demo).stdout
    '{"ok": true, "command": "demo", "data": {"n": 1}, "warnings": []}\\n'
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from ...domain.paths import printable
from . import safe_console

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping, Sequence

    from ...application.models import Notice


def _warnings(notices: Sequence[Notice]) -> list[dict[str, str]]:
    return [{"code": notice.code.value, "message": notice.message} for notice in notices]


def _echo_warnings(notices: Sequence[Notice]) -> None:
    for notice in notices:
        safe_console.echo(f"Warning: {printable(notice.message)}", err=True)


def _echo_json(document: Mapping[str, object]) -> None:
    safe_console.echo(json.dumps(document, ensure_ascii=True))


def emit_success(command: str, data: Mapping[str, object], notices: Sequence[Notice], *, as_json: bool) -> None:
    """Report a successful run: the envelope with ``--json``, else only the warning lines.

    Args:
        command: The command's name.
        data: The command's result; written only into the envelope.
        notices: The warnings, in the order they were produced.
        as_json: Whether ``--json`` was given.
    """
    if not as_json:
        _echo_warnings(notices)
        return
    _echo_json({"ok": True, "command": command, "data": dict(data), "warnings": _warnings(notices)})


def emit_failure(command: str, error: Exception, notices: Sequence[Notice], *, as_json: bool) -> None:
    """Report a failed run: the envelope with ``--json``, else the warnings and one ``Error:`` line.

    Args:
        command: The command's name.
        error: Why the run failed; its class name is the envelope's ``error.type``.
        notices: The warnings produced before the failure.
        as_json: Whether ``--json`` was given.
    """
    if not as_json:
        _echo_warnings(notices)
        safe_console.echo(f"Error: {printable(str(error))}", err=True)
        return
    _echo_json(
        {
            "ok": False,
            "command": command,
            "error": {"type": type(error).__name__, "message": str(error)},
            "warnings": _warnings(notices),
        }
    )


def _json(value: object) -> str:
    return json.dumps(value, ensure_ascii=True)


def emit_rows(
    command: str, head: Mapping[str, object], rows: Iterator[Mapping[str, object]], notices: Sequence[Notice]
) -> None:
    """Write the success envelope of a row listing, one row at a time, the list never built.

    The document is ``{"ok": true, "command", "data": {<head items>, "rows": [...]},
    "warnings"}`` followed by a newline, in the same form as :func:`emit_success` writes.

    A reader of this output goes by the exit code first: when *rows* raises after the opening
    part was written, the exception passes on unchanged and stdout holds an unfinished
    document; the caller then reports the failure on stderr and exits 1.

    Args:
        command: The command's name.
        head: The ``data`` members written before ``rows``.
        rows: The rows, each written as a JSON object as it arrives.
        notices: The warnings, in the order they were produced.

    Example:
        >>> from click.testing import CliRunner
        >>> import rich_click as click
        >>> @click.command()
        ... def demo() -> None:
        ...     emit_rows("demo", {"total": 1}, iter([{"a": 1}]), [])
        >>> CliRunner().invoke(demo).stdout
        '{"ok": true, "command": "demo", "data": {"total": 1, "rows": [{"a": 1}]}, "warnings": []}\\n'
    """
    members = "".join(f"{_json(key)}: {_json(value)}, " for key, value in head.items())
    safe_console.echo(f'{{"ok": true, "command": {_json(command)}, "data": {{{members}"rows": [', nl=False)
    separator = ""
    for row in rows:
        safe_console.echo(separator + _json(dict(row)), nl=False)
        separator = ", "
    safe_console.echo(f']}}, "warnings": {_json(_warnings(notices))}}}')


__all__ = ["emit_failure", "emit_rows", "emit_success"]
