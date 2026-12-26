"""The report of ``procmon``: each change with the programs behind it, the rest, the programs and the counts.

It is written while the result is read. Held are the current row and the numbers of the programs that were
described, at most :data:`_REMEMBERED` of them.

Contents:
    * :func:`count_changes` - the visible changes per category and how far they are explained.
    * :func:`echo_report` - the report on stdout.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

from sysdelta.application.models import RowQuery
from sysdelta.domain.classify import summarise
from sysdelta.domain.enums import DiffCategory, Explained, IncludeGroup
from sysdelta.domain.procmon import PASSIVE_EFFECTS

from . import safe_console
from .change_text import NOT_EXPLAINED, cell_text, how_it_led_there, place, program_name, seen_act

if TYPE_CHECKING:
    from collections.abc import Mapping

    from sysdelta.application.models import CauseRow, EventCounts, ProcmonResult
    from sysdelta.application.ports import ProcmonView

#: How many programs are remembered as described; past that they are described again.
_REMEMBERED: Final = 10_000
_NAME_WIDTH: Final = 13
#: The times of a PML log, which its reader writes in UTC; a CSV log has them in the words of its PC.
_UTC_TIME: Final = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T([0-9]{2}:[0-9]{2}:[0-9]{2})(?:\.[0-9]+)?Z")


@dataclass(frozen=True, slots=True, kw_only=True)
class ChangeCounts:
    """How many changes there are.

    Attributes:
        visible: Per category, how many of the visible changes are explained, possibly explained and not.
        hidden: How many changes each hidden group holds.
    """

    visible: Mapping[DiffCategory, Mapping[Explained, int]]
    hidden: Mapping[IncludeGroup, int]


def count_changes(result: ProcmonResult, include: frozenset[IncludeGroup]) -> ChangeCounts:
    """Count the changes of *result*, those of the groups *include* among the visible ones."""
    visible: dict[DiffCategory, dict[Explained, int]] = {category: {} for category in DiffCategory}
    hidden = dict.fromkeys(IncludeGroup, 0)
    for explained in Explained:
        tally = {
            (category, noise, volatile): count
            for (category, noise, volatile, found), count in result.tally.items()
            if found is explained
        }
        shown, kept_back = summarise(tally, include=include)
        for category, count in shown.items():
            visible[category][explained] = count
        for group, count in kept_back.items():
            hidden[group] += count
    return ChangeCounts(visible=visible, hidden=hidden)


def _span(first: object, last: object) -> str:
    """From when to when: the times of day in UTC and the zone, or the two texts of a CSV log, which names no zone."""
    texts = [cell_text(stored) for stored in (first, last)]
    day_times = [found[1] for found in map(_UTC_TIME.fullmatch, texts) if found]
    if len(day_times) == len(texts):
        return f"{' .. '.join(day_times)} UTC"
    return " .. ".join(text or "?" for text in texts)


class _Described:
    """The programs whose details were printed, by number."""

    def __init__(self, limit: int) -> None:
        self._limit = limit
        self._numbers: set[int | None] = set()

    def is_new(self, number: int | None) -> bool:
        """Tell whether program *number* is to be described now, and remember it."""
        if number in self._numbers:
            return False
        if len(self._numbers) >= self._limit:
            self._numbers.clear()
        self._numbers.add(number)
        return True


def _echo_cause(row: Mapping[str, object], *, describe: bool) -> None:
    """One line for what a program did, marked when it changed nothing, and lines about the program."""
    mark = f" [{cell_text(row['effect'])}]" if row["effect"] in PASSIVE_EFFECTS else ""
    did = f"{cell_text(row['operation'])} x{row['events']}{mark} {_span(row['first_time'], row['last_time'])}"
    safe_console.echo(f"  {program_name(row['process'], row['pid'])} {did}{how_it_led_there(row)}")
    if describe:
        for label, column in (("image path", "image_path"), ("user", "user"), ("command line", "command_line")):
            if row[column]:
                safe_console.echo(f"    {label}: {cell_text(row[column])}")


def _echo_explained(view: ProcmonView, include: frozenset[IncludeGroup], *, remembered: int) -> None:
    """Each change with a cause, and one line for each of its causes."""
    described = _Described(remembered)
    change: int | None = None
    for cause in view.causes(RowQuery(include=include)):
        row = cause.row
        if row["explained"] == Explained.NO:
            continue
        if cause.change_id != change:
            change = cause.change_id
            doubt = " (possible)" if row["explained"] == Explained.POSSIBLE else ""
            safe_console.echo(f"{cell_text(row['category'])} {place(row)}{doubt}")
        _echo_cause(row, describe=described.is_new(cause.process_id))
    if change is None:
        safe_console.echo("none")


def _echo_unexplained(view: ProcmonView, include: frozenset[IncludeGroup]) -> None:
    """Each change without a cause on one line, with everything that was seen at it."""
    change: int | None = None
    for cause in view.causes(RowQuery(include=include, unexplained=True)):
        if cause.change_id != change:
            if change is not None:
                safe_console.echo("")
            safe_console.echo(f"{cell_text(cause.row['category'])} {place(cause.row)}{NOT_EXPLAINED}", nl=False)
            separator = "; seen: "
        else:
            separator = ", "
        change = cause.change_id
        _echo_seen(cause, separator)
    safe_console.echo("none" if change is None else "")


def _echo_seen(cause: CauseRow, separator: str) -> None:
    if cause.process_id is not None:
        safe_console.echo(f"{separator}{seen_act(cause.row)}", nl=False)


def _echo_programs(view: ProcmonView, include: frozenset[IncludeGroup]) -> None:
    found = False
    for program in view.programs(include):
        found = True
        name = program_name(program.name, program.pid)
        safe_console.echo(f"  {name} changes {program.changes}, events {program.events}")
    if not found:
        safe_console.echo("  none")


def _echo_counts(counts: ChangeCounts, events: EventCounts) -> None:
    for category, explained in counts.visible.items():
        numbers = ", ".join(f"{answer.value} {explained[answer]}" for answer in Explained)
        safe_console.echo(f"  {category.value:<{_NAME_WIDTH}}{numbers}")
    hidden = ", ".join(
        f"{group.value} {counts.hidden[group]}"
        for group in (IncludeGroup.SELF, IncludeGroup.NOISE, IncludeGroup.VOLATILE)
    )
    safe_console.echo(f"hidden: {hidden}")
    safe_console.echo(
        f"events: read {events.read}, changing {events.changing}, outside time {events.outside_time}, "
        f"outside roots {events.outside_roots}, without user {events.without_user}, "
        f"write-back {events.write_back}, damaged {events.damaged}, unknown {events.unknown}"
    )


def echo_report(
    view: ProcmonView, result: ProcmonResult, *, include: frozenset[IncludeGroup], remembered: int = _REMEMBERED
) -> None:
    """Write the report of a run to stdout while its result file is read.

    Args:
        view: The open result file.
        result: What the run counted.
        include: The hidden groups of changes to report too.
        remembered: How many programs are remembered as described.

    Raises:
        SysdeltaError: The result file cannot be read.
    """
    _echo_explained(view, include, remembered=remembered)
    safe_console.echo("\nNot explained:")
    _echo_unexplained(view, include)
    safe_console.echo("\nPrograms:")
    _echo_programs(view, include)
    safe_console.echo("\nChanges:")
    _echo_counts(count_changes(result, include), result.events)
    safe_console.echo(f"user: {'not known' if result.user_sid is None else cell_text(result.user_sid)}")


__all__ = ["ChangeCounts", "count_changes", "echo_report"]
