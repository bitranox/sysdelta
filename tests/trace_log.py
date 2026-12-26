r"""Write the events of a made-up log into a trace and read back who did what, in a few words per line.

Imported by bare name (``pythonpath`` in pyproject puts ``tests/`` on ``sys.path``).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, NamedTuple

from sysdelta.application.models import TracedEvent
from sysdelta.domain.enums import ChangeEffect, SubjectKind
from sysdelta.domain.procmon_paths import SEPARATOR, RowSubject, Subject, event_subject

if TYPE_CHECKING:
    from sysdelta.adapters.store.trace import TraceStore
    from sysdelta.application.models import Act

__all__ = ["Found", "Name", "TraceLog", "file", "key", "value"]


class Name(NamedTuple):
    """A file, key or value as a log writes it, and the key a value lies in."""

    shown: str
    subject: Subject
    value_key: Subject | None = None

    @property
    def looked_up(self) -> RowSubject:
        return RowSubject(self.subject, self.value_key)


class Found(NamedTuple):
    """An act without its times, short enough to list in a test."""

    process: int
    effect: str
    events: int = 1
    earlier: bool = False
    via: str | None = None


def file(path: str) -> Name:
    r"""The file ``C:\<path>``."""
    shown = f"C:\\{path}"
    return Name(shown, event_subject(SubjectKind.FILE, shown).subject)


def key(path: str) -> Name:
    r"""The key ``HKCU\<path>``."""
    shown = f"HKCU\\{path}"
    return Name(shown, event_subject(SubjectKind.KEY, shown).subject)


def value(path: str, name: str) -> Name:
    r"""The value *name* of the key ``HKCU\<path>``."""
    owner = key(path)
    subject = event_subject(SubjectKind.VALUE, f"{owner.shown}\\{name}").subject
    assert subject.key.startswith(owner.subject.key + SEPARATOR)
    return Name(f"{owner.shown}\\{name}", subject, owner.subject)


class TraceLog:
    """Records events one after the other; the time of each is its number in the log."""

    def __init__(self, trace: TraceStore) -> None:
        self.trace = trace
        self.events = 0

    def add(
        self, process: int, effect: ChangeEffect, name: Name, new: Name | None = None, *, operation: str | None = None
    ) -> None:
        """Record one effect; its operation is named after the effect unless one is given."""
        self.events += 1
        self.trace.record(
            TracedEvent(
                subject=name.subject,
                shown_path=name.shown,
                process_id=process,
                operation=operation or f"Do {effect.value}",
                effect=effect,
                time=f"t{self.events}",
                new_subject=new.subject if new else None,
                new_shown_path=new.shown if new else None,
            )
        )

    def create(self, process: int, name: Name) -> None:
        self.add(process, ChangeEffect.CREATE, name)

    def write(self, process: int, name: Name) -> None:
        self.add(process, ChangeEffect.WRITE, name)

    def delete(self, process: int, name: Name) -> None:
        self.add(process, ChangeEffect.DELETE, name)

    def open_to_delete(self, process: int, name: Name) -> None:
        """Record that a file was opened so that it goes when it is closed."""
        self.add(process, ChangeEffect.DELETE, name, operation="CreateFile")

    def take_back(self, name: Name) -> None:
        """Record that the marks that would delete a file are off."""
        self.events += 1
        self.trace.take_back_deletion(name.subject)

    def rename(self, process: int, old: Name, new: Name) -> None:
        self.add(process, ChangeEffect.RENAME, old, new)

    def link(self, process: int, existing: Name, new: Name) -> None:
        self.add(process, ChangeEffect.LINK, existing, new)

    def acts(self, *names: Name) -> list[Act]:
        return list(self.trace.acts_on([name.looked_up for name in names]))

    def naming(self, *names: Name) -> list[int]:
        """The processes whose link gave the change that has *names* its name."""
        return [act.process_id for act in self.acts(*names) if act.gave_name]

    def found(self, *names: Name) -> list[Found]:
        """What was done to one change that has *names*, in the order the trace gives it."""
        return [Found(act.process_id, act.effect.value, act.events, act.earlier, act.via) for act in self.acts(*names)]
