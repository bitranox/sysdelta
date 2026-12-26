"""The ``explain_changes`` use case: name the programs behind each change of a diff.

The logs are read once. Every event that changes something goes into a working store (the
:class:`~sysdelta.application.ports.Trace`), wherever it happened, because a file written elsewhere can be moved
into a root later. Then every change of the diff is looked up there, judged by
:class:`~sysdelta.domain.procmon.Verdict` and written to the result with its causes. Memory holds one event, one
change, the names of the roots, a number for each process and the few names a warning lists, whatever the number of
events and changes.

A log calls the hive of the user it was recorded by ``HKCU`` and does not say who that was. A user whose hive the
log names by the SID is somebody else, so the user is settled after the last event; every event counts for this,
those that change nothing or happened at another time included, so that no option changes the answer.

Example:
    >>> _short_host("PC-ONE.example.com") == _short_host("pc-one")
    True
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Final, NamedTuple

from ..domain.enums import ChangeEffect, NoticeCode, SubjectKind
from ..domain.errors import LogSelectionError
from ..domain.paths import safe_text
from ..domain.procmon import (
    ProcessSeen,
    Verdict,
    effects_of,
    into_stream_effects,
    is_known_operation,
    is_system,
    passive_effect,
    process_identity,
    stream_effects,
    takes_back_deletion,
)
from ..domain.procmon_paths import (
    event_subject,
    is_at_or_below,
    is_beyond_bounds,
    kind_of_operation,
    moved_path,
    row_subjects,
    shown_sid,
    user_sids,
)
from .leftovers import leftover_notice, search_leftovers
from .models import EventCounts, Notice, ProcmonHead, ProcmonResult, TracedEvent
from .sightings import RootSightings, unseen_notice

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator, Sequence

    from ..domain.enums import DiffCategory, Explained
    from ..domain.procmon import LogEvent
    from ..domain.procmon_paths import ChangeRow, Subject
    from .models import DiffRootPaths, ProcmonRequest
    from .ports import (
        DiffReading,
        LogSource,
        OpenChanges,
        OpenLogs,
        OpenTrace,
        ProcmonSink,
        Progress,
        Trace,
        WriteProcmon,
    )

#: How often the progress is told, in seconds.
_PROGRESS_SECONDS: Final = 5.0
#: How many different unknown operations are kept by name, and how much of each: the names come from the log.
_NAMES_KEPT: Final = 100
_NAME_LENGTH: Final = 60
#: Windows shortens a computer's name to this many characters where it uses the NetBIOS name.
_HOST_LENGTH: Final = 15

#: The effects that give a thing a new name.
_NAMING: Final = frozenset({ChangeEffect.RENAME, ChangeEffect.LINK})

_HKCU: Final = event_subject(SubjectKind.KEY, "HKCU").subject
_WINDOWS_PATH_RE: Final = re.compile(r"[A-Za-z]:|\\\\")


@dataclass(frozen=True, slots=True, kw_only=True)
class ProcmonPorts:
    """The adapters :func:`explain_changes` works with; ``clock`` gives seconds that never go back."""

    open_changes: OpenChanges
    open_logs: OpenLogs
    open_trace: OpenTrace
    write_result: WriteProcmon
    clock: Callable[[], float]


@dataclass(frozen=True, slots=True)
class _Places:
    """The parts of the computer a diff covers."""

    files: tuple[str, ...]
    keys: tuple[str, ...]

    @classmethod
    def of(cls, roots: Sequence[DiffRootPaths]) -> _Places:
        paths = [path for root in roots if not root.is_registry for path in (root.old_os_path, root.new_os_path)]
        files = {event_subject(SubjectKind.FILE, path).subject.key for path in paths if path is not None}
        labels = [root.label for root in roots if root.is_registry]
        keys = {event_subject(SubjectKind.KEY, label).subject.key for label in labels}
        if user_sids(labels):
            keys.add(_HKCU.key)
        return cls(tuple(files), tuple(keys))

    def hold(self, subject: Subject | None) -> bool:
        if subject is None:
            return False
        tops = self.files if subject.kind == SubjectKind.FILE else self.keys
        return any(is_at_or_below(subject.key, top) for top in tops)


@dataclass(slots=True)
class _Seen:
    """What was counted and noted while the logs were read."""

    read: int = 0
    damaged: int = 0
    changing: int = 0
    outside_time: int = 0
    outside_roots: int = 0
    below_hkcu: int = 0
    write_back: int = 0
    unknown: int = 0
    unknown_names: dict[str, None] = field(default_factory=dict[str, None])
    #: Users of the diff the logs name by their SID.
    other_users: set[str] = field(default_factory=set[str])
    more_names: bool = False
    #: Whether an event came without a date, and whether one with a date was between the snapshots.
    undated: bool = False
    within: bool = False

    def note_unknown(self, operation: str) -> None:
        self.unknown += 1
        name = safe_text(operation[:_NAME_LENGTH])
        if name in self.unknown_names or len(self.unknown_names) < _NAMES_KEPT:
            self.unknown_names[name] = None
        else:
            self.more_names = True

    def counts(self, *, user_known: bool) -> EventCounts:
        return EventCounts(
            read=self.read,
            changing=self.changing,
            outside_time=self.outside_time,
            outside_roots=self.outside_roots,
            without_user=0 if user_known else self.below_hkcu,
            write_back=self.write_back,
            damaged=self.damaged,
            unknown=self.unknown,
        )


class _Deed(NamedTuple):
    """What an event did to the thing its path names; the last two only when it gave a new name."""

    subject: Subject
    effects: tuple[ChangeEffect, ...]
    target: Subject | None
    new_path: str | None


def _named_keys(event: LogEvent, kind: SubjectKind) -> tuple[str, ...]:
    """Return the key of the path of *event*, and that of the new path when it has one."""
    key = event_subject(kind, event.path).subject.key
    new = event.detail.new_path
    return (key,) if new is None else (key, event_subject(kind, moved_path(kind, event.path, new)).subject.key)


def _deed(event: LogEvent, kind: SubjectKind, effects: tuple[ChangeEffect, ...]) -> _Deed:
    subject, stream = event_subject(kind, event.path)
    done = stream_effects(effects) if stream else effects
    if event.detail.new_path is None or _NAMING.isdisjoint(done):
        return _Deed(subject, done, None, None)
    new_path = moved_path(kind, event.path, event.detail.new_path)
    target, into_stream = event_subject(kind, new_path)
    if into_stream:
        return _Deed(subject, into_stream_effects(done), None, None)
    return _Deed(subject, done, target, new_path)


class _Reading:
    """Takes the events of the logs into the trace, one at a time."""

    def __init__(self, diff: DiffReading, trace: Trace, sink: ProcmonSink, *, all_events: bool) -> None:
        self.seen = _Seen()
        self.sightings = RootSightings(diff.roots)
        self._window = diff.window_ns
        self._places = _Places.of(diff.roots)
        self._users = frozenset(user_sids(root.label for root in diff.roots))
        self._trace = trace
        self._sink = sink
        self._all_events = all_events
        #: The number in the result of every process of the logs so far, by its identity.
        self._processes: dict[bytes, int] = {}
        #: The number of each process of the current log in the result, and whether it is System.
        self._numbers: dict[int, tuple[int, bool]] = {}

    def begin_log(self) -> None:
        """Forget the processes of the log before: each log numbers its own."""
        self._numbers.clear()

    def take_process(self, found: ProcessSeen) -> None:
        """Give *found* its number in the result, the one it has already when a log before named it."""
        identity = process_identity(found.process)
        number = self._processes.get(identity)
        if number is None:
            number = self._processes[identity] = len(self._processes) + 1
            self._sink.add_process(number, found.process)
        self._numbers[found.number] = (number, is_system(found.process))

    def take_event(self, event: LogEvent) -> None:
        kind = kind_of_operation(event.operation)
        keys = _named_keys(event, kind)
        # Before anything is left out: an event at any time and of any kind shows how the log names a place.
        self.sightings.note(kind, keys)
        if any(is_beyond_bounds(key) for key in keys):
            self.seen.damaged += 1
            return
        if kind != SubjectKind.FILE:
            self._note_user(event.path)
        if not self._is_between_the_snapshots(event.time_ns):
            self.seen.outside_time += 1
            return
        if not is_known_operation(event.operation):
            self.seen.note_unknown(event.operation)
        number, by_system = self._numbers[event.process]
        effects = effects_of(event, by_system=by_system)
        if effects:
            self.seen.changing += 1
            self.seen.write_back += ChangeEffect.WRITE_BACK in effects
        elif takes_back_deletion(event):
            self._keep(event.path)
        if not (effects or self._all_events):
            return
        self._place(event, kind, number, effects)

    def _keep(self, path: str) -> None:
        """Take the marks off the file *path*; that a stream of it stays says nothing about the file."""
        subject, stream = event_subject(SubjectKind.FILE, path)
        if not stream:
            self._trace.take_back_deletion(subject)

    def _note_user(self, path: str) -> None:
        sid = shown_sid(path)
        if sid in self._users:
            self.seen.other_users.add(sid)

    def _is_between_the_snapshots(self, time_ns: int | None) -> bool:
        if time_ns is None:
            self.seen.undated = True
            return True
        within = self._window is None or self._window[0] <= time_ns <= self._window[1]
        self.seen.within = self.seen.within or within
        return within

    def _place(self, event: LogEvent, kind: SubjectKind, number: int, effects: tuple[ChangeEffect, ...]) -> None:
        """Record *event* when it changed something, and otherwise only when it is about a root of the diff."""
        subject, done, target, new_path = _deed(event, kind, effects)
        if effects and is_at_or_below(subject.key, _HKCU.key) and self._users:
            self.seen.below_hkcu += 1
        if not (self._places.hold(subject) or self._places.hold(target)):
            self.seen.outside_roots += 1
            if not effects:
                return
        for effect in done or (passive_effect(event),):
            names = (target, new_path) if effect in _NAMING else (None, None)
            self._trace.record(
                TracedEvent(
                    subject=subject,
                    shown_path=event.path,
                    process_id=number,
                    operation=event.operation,
                    effect=effect,
                    time=event.time,
                    new_subject=names[0],
                    new_shown_path=names[1],
                )
            )


def _read_logs(logs: Sequence[LogSource], reading: _Reading, clock: Callable[[], float], told: Progress | None) -> None:
    """Hand every item of *logs* to *reading*, and tell *told* now and then how many events were read."""
    due = clock() + _PROGRESS_SECONDS
    for log in logs:
        reading.begin_log()
        for item in log.items():
            if isinstance(item, ProcessSeen):
                reading.take_process(item)
                continue
            reading.take_event(item)
            now = clock()
            if now >= due:
                due = now + _PROGRESS_SECONDS
                if told is not None:
                    told(reading.seen.read + log.read)
        reading.seen.read += log.read
        reading.seen.damaged += log.damaged


# --- the user behind HKCU ---


def _asked_user(request: ProcmonRequest, users: Sequence[str]) -> str | None:
    """Return the user the request names, None when it names nobody; refuse one the diff does not hold."""
    if request.user_sid is None:
        return None
    sid = request.user_sid.upper()
    if sid in users:
        return sid
    held = f"it holds {', '.join(users)}" if users else "it holds no user hives"
    raise LogSelectionError(f"{safe_text(request.user_sid)}: no user with this SID is in the diff; {held}")


def _found_user(users: Sequence[str], others: set[str]) -> str | None:
    """Return the one user of the diff the logs never name by the SID, None unless there is exactly one."""
    left = [sid for sid in users if sid not in others]
    return left[0] if len(left) == 1 else None


# --- the warnings ---


def _short_host(name: str) -> str:
    return name.partition(".")[0][:_HOST_LENGTH].casefold()


def _host_notices(logs: Sequence[LogSource], hosts: tuple[str, str]) -> Iterator[Notice]:
    known = {_short_host(host): host for host in hosts if host}
    others = dict.fromkeys(log.host for log in logs if log.host and _short_host(log.host) not in known)
    if known and others:
        recorded, taken = (safe_text(", ".join(names)) for names in (others, known.values()))
        message = f"the log was recorded on {recorded}, the snapshots were taken on {taken}"
        yield Notice(code=NoticeCode.LOG_OTHER_HOST, message=message)


def _event_notices(seen: _Seen) -> Iterator[Notice]:
    if seen.outside_time and not seen.within:
        yield Notice(code=NoticeCode.LOG_NO_OVERLAP, message="no event of the log lies between the two snapshots")
    elif not seen.changing:
        message = f"none of the {seen.read} events of the log changes anything between the two snapshots"
        yield Notice(code=NoticeCode.LOG_NO_EVENTS, message=message)
    if seen.undated:
        message = "the log is a CSV, whose times have no date: events before and after the snapshots count too"
        yield Notice(code=NoticeCode.LOG_WITHOUT_DATES, message=message)
    if seen.damaged:
        yield Notice(
            code=NoticeCode.LOG_DAMAGED_EVENTS, message=f"{seen.damaged} events could not be read and were left out"
        )
    if seen.unknown:
        named = ", ".join(seen.unknown_names) + (" and others" if seen.more_names else "")
        message = f"{seen.unknown} events have an operation sysdelta does not know: {named}"
        yield Notice(code=NoticeCode.LOG_UNKNOWN_OPERATIONS, message=message)


def _possible_users(users: Sequence[str], seen: _Seen) -> Sequence[str]:
    """Return the users the log's ``HKCU`` can still be."""
    return [sid for sid in users if sid not in seen.other_users] or users


def _user_notice(left: Sequence[str], seen: _Seen) -> Notice:
    message = (
        f"the log does not say which user its HKCU is, so {seen.below_hkcu} events there match nothing; "
        f"name the user with --user, one of {', '.join(left)}"
    )
    return Notice(code=NoticeCode.LOG_USER_UNKNOWN, message=message)


def _root_notices(roots: Sequence[DiffRootPaths]) -> Iterator[Notice]:
    folders = [root for root in roots if not root.is_registry]
    paths = [path for root in folders for path in (root.old_os_path, root.new_os_path) if path is not None]
    if folders and not any(_WINDOWS_PATH_RE.match(path) for path in paths):
        message = "no folder of the diff has a Windows path, so no event of the log can be about its files"
        yield Notice(code=NoticeCode.LOG_NO_WINDOWS_ROOT, message=message)


def _unseen_notices(
    unseen: Iterable[DiffRootPaths], told: Sequence[Notice], *, changed: set[str], left: Sequence[str]
) -> Iterator[Notice]:
    """Warn of the roots of *unseen* with changes, unless a warning of *told* says more exactly why.

    Args:
        unseen: The roots no event lies in.
        told: The other warnings.
        changed: The labels of the roots with changes.
        left: The users the log's ``HKCU`` can be.
    """
    codes = {notice.code for notice in told}
    if codes & {NoticeCode.LOG_NO_OVERLAP, NoticeCode.LOG_NO_EVENTS}:
        return
    asked = left if NoticeCode.LOG_USER_UNKNOWN in codes else ()
    no_folders = NoticeCode.LOG_NO_WINDOWS_ROOT in codes
    notice = unseen_notice(
        root
        for root in unseen
        if root.label in changed and not (shown_sid(root.label) in asked if root.is_registry else no_folders)
    )
    if notice is not None:
        yield notice


# --- the run ---


@dataclass(slots=True)
class _Judged:
    """What was counted while the changes were written."""

    tally: Counter[tuple[DiffCategory, bool, bool, Explained]] = field(
        default_factory=Counter["tuple[DiffCategory, bool, bool, Explained]"]
    )
    causes: int = 0
    #: The labels of the roots with changes.
    changed: set[str] = field(default_factory=set[str])

    def judge(self, change: ChangeRow, trace: Trace, sink: ProcmonSink, *, user_sid: str | None) -> None:
        """Write *change* and its causes. What was done to it is read twice, so that no list of it is held."""
        subjects = row_subjects(change, user_sid=user_sid)
        verdict = Verdict.of(trace.acts_on(subjects), change)
        sink.add_change(change, verdict.explained)
        self.changed.add(change.root)
        self.tally[change.category, change.noise, change.volatile, verdict.explained] += 1
        for act in trace.acts_on(subjects):
            if verdict.keeps(act):
                sink.add_cause(change.change_id, act)
                self.causes += 1


def _fill(
    request: ProcmonRequest, ports: ProcmonPorts, progress: Progress | None, *, sink: ProcmonSink
) -> ProcmonResult:
    with ports.open_changes(request.diff) as diff:
        users = user_sids(root.label for root in diff.roots)
        user_sid = _asked_user(request, users)
        with ports.open_logs(request.logs) as logs, ports.open_trace(request.output) as trace:
            reading = _Reading(diff, trace, sink, all_events=request.all_events)
            _read_logs(logs, reading, ports.clock, progress)
            seen = reading.seen
            user_sid = user_sid or _found_user(users, seen.other_users)
            judged = _Judged()
            for change in diff.changes():
                judged.judge(change, trace, sink, user_sid=user_sid)
            notices = [*_host_notices(logs, diff.hosts), *_event_notices(seen), *_root_notices(diff.roots)]
        left = _possible_users(users, seen)
        if user_sid is None and seen.below_hkcu:
            notices.append(_user_notice(left, seen))
        unseen = reading.sightings.unseen(user_sid=user_sid)
        notices.extend(_unseen_notices(unseen, tuple(notices), changed=judged.changed, left=left))
        head = ProcmonHead(
            roots=diff.roots,
            user_sid=user_sid,
            events=seen.counts(user_known=user_sid is not None),
            notices=tuple(notices),
        )
        sink.finish(head)
    # After the trace is deleted, so that what lies there now is not this run's. The result does not keep the
    # notice: it is about the folder on this day.
    leftover = leftover_notice(str(request.output), search_leftovers(sink.leftover_partials()))
    return ProcmonResult(
        output=request.output,
        changes=judged.tally.total(),
        causes=judged.causes,
        user_sid=user_sid,
        events=head.events,
        tally=dict(judged.tally),
        notices=head.notices if leftover is None else (*head.notices, leftover),
    )


def explain_changes(request: ProcmonRequest, *, ports: ProcmonPorts, progress: Progress | None = None) -> ProcmonResult:
    """Match Process Monitor logs with a diff and write who made each change.

    Args:
        request: The diff, the logs, the output and the options.
        ports: The adapters.
        progress: Told every five seconds how many events were read; None tells nobody.

    Returns:
        What was counted; the changes and their causes are in the file at ``request.output``.

    Raises:
        LogSelectionError: The logs do not go together, or ``request.user_sid`` is not in the diff.
        LogFormatError: A log is none, or is damaged.
        StoreFormatError: The diff is none, or is damaged.
        OutputExistsError: The output exists and ``request.force`` is not set.
        StoreAccessError: The output is one of the inputs, or a file cannot be read or written.
    """
    return ports.write_result(request, lambda sink: _fill(request, ports, progress, sink=sink))


__all__ = ["ProcmonPorts", "explain_changes"]
