"""The result envelope the snapshot commands share: one JSON document, or warning and error lines.

With ``--json`` nothing but the envelope reaches stdout, one document followed by a newline:

- success: ``{"ok": true, "command", "data", "warnings": [{"code", "message"}]}``
- failure: ``{"ok": false, "command", "error": {"type", "message"}, "warnings"}``

Without ``--json`` each warning is one ``Warning: <message>`` line on stderr and a failure is
one ``Error: <message>`` line on stderr; each command prints its own human result on stdout.
A message can carry a file name, so every text a command shows goes through
:func:`display_text`, and every text in the envelope through
:func:`~sysdelta.domain.paths.safe_text`: an undecodable byte of a name reads as the escape the
store holds for it, the same in both forms and in ``show``.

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

from ...domain.paths import printable, safe_text
from . import safe_console

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping, Sequence

    from ...application.models import Notice


def display_text(text: str) -> str:
    r"""Return *text* as a command shows it on a terminal: ``safe_text``, then ``printable``.

    ``safe_text`` writes an undecodable byte of a file name (a lone surrogate) as its escape, the
    form a store holds and ``show`` prints; ``printable`` escapes control characters, so a name
    cannot send terminal escapes. Without the first, the console writes the byte as ``?`` or raw.

    Args:
        text: A message, path or label about to be printed.

    Returns:
        The escaped text.

    Example:
        >>> display_text("u" + chr(0xDCFF) + "d" + chr(0x1B))
        'u\\udcffd\\x1b'
    """
    return printable(safe_text(text))


def _warnings(notices: Sequence[Notice]) -> list[dict[str, str]]:
    return [{"code": notice.code.value, "message": safe_text(notice.message)} for notice in notices]


def _echo_warnings(notices: Sequence[Notice]) -> None:
    for notice in notices:
        safe_console.echo(f"Warning: {display_text(notice.message)}", err=True)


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
        safe_console.echo(f"Error: {display_text(str(error))}", err=True)
        return
    _echo_json(
        {
            "ok": False,
            "command": command,
            "error": {"type": type(error).__name__, "message": safe_text(str(error))},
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


__all__ = ["display_text", "emit_failure", "emit_rows", "emit_success"]
