"""Opens the Process Monitor logs of one recording, whichever way they were saved."""

from __future__ import annotations

from contextlib import ExitStack, closing, contextmanager
from itertools import combinations
from typing import TYPE_CHECKING, Final

from ...domain.errors import LogSelectionError, StoreAccessError
from .csv_log import open_csv
from .log_file import LogFile
from .pml import open_pml

if TYPE_CHECKING:
    from collections.abc import Generator, Sequence
    from pathlib import Path

    from ...application.ports import LogSource

_PML_SIGNATURE: Final = b"PML_"


@contextmanager
def open_logs(paths: Sequence[Path]) -> Generator[Sequence[LogSource]]:
    """Open the logs of one recording and close them when the block ends, however it ends.

    Args:
        paths: The files, all PML or all CSV; the content tells which, not the name.

    Yields:
        The logs: PML in the order of their first events, one without events last, CSV as given.

    Raises:
        LogSelectionError: The logs are of different kinds, or one file is given twice.
        LogFormatError: A file is no log, or is damaged.
        StoreAccessError: A file cannot be read, or is not a regular file.
    """
    pml = [path for path in paths if _is_pml(path)]
    _check_selection(paths, pml)
    with ExitStack() as opened:
        logs = [opened.enter_context(closing(open_pml(path) if pml else open_csv(path))) for path in paths]
        # The sort is stable, and no CSV has a first time.
        yield sorted(logs, key=_first_time)


def _first_time(log: LogSource) -> tuple[bool, int]:
    return log.first_time_ns is None, log.first_time_ns or 0


def _is_pml(path: Path) -> bool:
    with closing(LogFile(path)) as file:
        return file.read_up_to(0, len(_PML_SIGNATURE)) == _PML_SIGNATURE


def _check_selection(paths: Sequence[Path], pml: Sequence[Path]) -> None:
    for first, second in combinations(paths, 2):
        if _is_same_file(first, second):
            msg = f"{second}: the same log as {first}; give each log once"
            raise LogSelectionError(msg)
    csv = [path for path in paths if path not in pml]
    if pml and csv:
        msg = f"{pml[0]} is a PML log and {csv[0]} is not; save all logs in one format, PML or CSV"
        raise LogSelectionError(msg)


def _is_same_file(first: Path, second: Path) -> bool:
    try:
        return first.samefile(second)
    except OSError as exc:
        msg = f"{second}: cannot read the log: {exc}"
        raise StoreAccessError(msg) from exc


__all__ = ["open_logs"]
