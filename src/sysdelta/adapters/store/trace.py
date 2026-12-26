r"""The working store of ``sysdelta procmon``: who did what to a file, key or value, whatever it was called then.

It takes the events of a log one by one and follows names while they arrive, in tables on disk. A *life* is one
stretch of the log in which a name belonged to one file; a *node* is the file itself, shared by the names it had
one after the other (rename) or at once (hard link). What a process did is counted per life.

What an event does to the names:

- CREATE gives the name a new life of a new node. DELETE ends the life; what follows without a CREATE still
  belongs to it, but a value, for which no create event exists, starts anew with its next WRITE.
- The DELETE of a file only marks it: it goes when it is closed. A mark that is taken back before the name began
  another life was no deletion, whoever set it and whoever took it back: the life goes on without it. The DELETE of
  an open with Delete On Close is not taken back: it stays, and with it the end of the life.
- RENAME gives everything at or below the old name a life of the same node under the new one and ends what was
  there. LINK gives the new name a life of the node of the existing one.
- A log can go on calling a thing by its old name, for example through a handle opened before the rename. An
  *alias* sends such an event to the new name until the old name is made again. What lies in a renamed folder has
  an old name for each older name of the folder, so its own rename adds an alias for each of those too.
- A log can claim a rename to a place below the old name, which Windows refuses. The names move, but no alias is made:
  it would lead to a name that it applies to again.
- When a move brings the folder or key around a name after the last life of that name ended, the next event under it
  is the first of a new life: it is about what came along, which the log had not named yet.
- What is made, removed or renamed, and every value that is set, is a CHILD act on its folder or key.

What is found for a name:

a. what was done under it, ``earlier`` where it then belonged to another file than last, or to one that was gone
   when a move brought the folder or key around it there;
b. what was done to the content of its file under other names, while the name still exists;
c. the moves that brought it there, back to the first or to where another file took the name;
d. the other moves of it or of a folder around it, ``earlier`` where they lie before its last life;
e. a hive loaded at a key around it, and for a value the deletion of its key.

A LINK is counted once, for the life of the existing name, and found under every name of the file. It is marked
``gave_name`` for the name it made.

One thing stays wrong: a rename adds at most 100 older spellings, those with the fewest renamed folders first. An event
through a further one goes where its folder went: when the file there was renamed and its old name was made again, to
that new file.

What a mark means for the folder waits in a table of its own until a question is asked, because the acts of a folder
no longer say which of its files each was about. So a mark taken back after a question still counts for the folder.

Memory holds a bounded number of names and of acts not yet written, and SQLite's page cache of fixed size. For one name
it holds all names around it, so a path has at most ``MAX_KEY_NAMES`` names. The caller takes no event beyond that, but
moves can put a longer path together: what a move would take there is followed no further, an event that an old name
would lead there stays under the old name, and nothing is found for a change that lies there.

Example:
    >>> import tempfile
    >>> from pathlib import Path
    >>> from sysdelta.adapters.store.connection import create_partial
    >>> from sysdelta.application.models import TracedEvent
    >>> from sysdelta.domain.enums import ChangeEffect, SubjectKind
    >>> from sysdelta.domain.procmon_paths import RowSubject, event_subject
    >>> a, b = (event_subject(SubjectKind.FILE, f"C:\\work\\{name}").subject for name in "ab")
    >>> with tempfile.TemporaryDirectory() as folder, TraceStore(create_partial(Path(folder) / "trace")) as trace:
    ...     trace.record(TracedEvent(
    ...         subject=a, shown_path="C:\\work\\a", process_id=1, operation="WriteFile",
    ...         effect=ChangeEffect.WRITE, time="10:00",
    ...     ))
    ...     trace.record(TracedEvent(
    ...         subject=a, shown_path="C:\\work\\a", process_id=2, operation="SetRenameInformationFile",
    ...         effect=ChangeEffect.RENAME, time="10:01", new_subject=b, new_shown_path="C:\\work\\b",
    ...     ))
    ...     [(act.process_id, act.effect.value) for act in trace.acts_on([RowSubject(b, None)])]
    [(1, 'write'), (2, 'rename')]
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from types import MappingProxyType
from typing import TYPE_CHECKING, Final, NamedTuple, Self

from ...application.models import Act
from ...domain.enums import ChangeEffect, SubjectKind
from ...domain.procmon import OPENING
from ...domain.procmon_paths import (
    MAX_KEY_LENGTH,
    MAX_KEY_NAMES,
    SEPARATOR,
    Subject,
    ancestors,
    is_at_or_below,
    is_beyond_bounds,
)
from .connection import bindable, create_store, fetched_rows, store_error

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Mapping, Sequence
    from pathlib import Path

    from ...application.models import TracedEvent
    from ...domain.procmon_paths import RowSubject

#: The page cache of this store, in KiB. The other stores are written in order and need 256 KiB; this one
#: looks up a random name per event: 1,200,000 events took 64 us each with 256 KiB and 23 us with 64 MiB.
_CACHE_SIZE_KIB: Final = 64 * 1024
_BOUNDS: Final = MappingProxyType({"max_length": MAX_KEY_LENGTH, "max_names": MAX_KEY_NAMES})
#: The names whose current life is kept in memory. All are dropped when names change hands.
_KNOWN_NAMES_MAX: Final = 4_096
#: The acts that wait in memory for one common write.
_WAITING_ACTS_MAX: Final = 5_000
#: The moves of one name that are followed back.
_CHAIN_MAX: Final = 1_000
#: The old names replaced in one name. Each step uses up at least one folder or key of the name, because a later
#: move of what lies around carries the older aliases along; so this only cuts names deeper than any log holds.
_ALIAS_STEPS_MAX: Final = 100
#: The older spellings of its old name that one rename adds as aliases. They double with every renamed folder that
#: lies in another; real logs hold one to three, so this only stops a log made to fill the disk.
_SPELLINGS_MAX: Final = 100

#: ``names`` holds the last life of each name, ``moves`` each rename, ``aliases`` where an old name went and how
#: many renamed folders or keys that name spells the old way. ``linked`` is the life of the existing name for a life
#: that a LINK began. ``marks`` holds what the deletions of a life mean for its folder, ``parent_life``, until they
#: are settled as acts of it. The ``reached`` tables and ``found`` belong to the question last asked. They are no TEMP
#: tables, because those lie in the system's temp folder, which is often memory.
TRACE_SCHEMA: Final = """
CREATE TABLE names (
    space TEXT NOT NULL, name TEXT NOT NULL, life INTEGER NOT NULL, live INTEGER NOT NULL,
    PRIMARY KEY (space, name)
) WITHOUT ROWID;
CREATE TABLE lives (
    life INTEGER PRIMARY KEY, space TEXT NOT NULL, name TEXT NOT NULL, node INTEGER NOT NULL,
    started INTEGER NOT NULL, began TEXT NOT NULL, linked INTEGER
);
CREATE INDEX lives_name ON lives (space, name);
CREATE INDEX lives_node ON lives (node);
CREATE TABLE acts (
    life INTEGER NOT NULL, process INTEGER NOT NULL, operation TEXT NOT NULL, effect TEXT NOT NULL,
    events INTEGER NOT NULL, first_time TEXT NOT NULL, last_time TEXT NOT NULL,
    first_position INTEGER NOT NULL, last_position INTEGER NOT NULL,
    PRIMARY KEY (life, process, operation, effect)
) WITHOUT ROWID;
CREATE TABLE marks (
    life INTEGER NOT NULL, parent_life INTEGER NOT NULL, process INTEGER NOT NULL, operation TEXT NOT NULL,
    events INTEGER NOT NULL, first_time TEXT NOT NULL, last_time TEXT NOT NULL,
    first_position INTEGER NOT NULL, last_position INTEGER NOT NULL,
    PRIMARY KEY (life, parent_life, process, operation)
) WITHOUT ROWID;
CREATE INDEX marks_parent ON marks (parent_life, last_position);
CREATE TABLE aliases (
    space TEXT NOT NULL, old TEXT NOT NULL, new TEXT NOT NULL, replaced INTEGER NOT NULL,
    PRIMARY KEY (space, old)
) WITHOUT ROWID;
CREATE INDEX aliases_new ON aliases (space, new, replaced, old);
CREATE TABLE moves (
    position INTEGER PRIMARY KEY, space TEXT NOT NULL, old TEXT NOT NULL, new TEXT NOT NULL,
    old_shown TEXT NOT NULL, new_shown TEXT NOT NULL, process INTEGER NOT NULL, operation TEXT NOT NULL,
    time TEXT NOT NULL
);
CREATE INDEX moves_old ON moves (space, old);
CREATE INDEX moves_new ON moves (space, new);
CREATE TABLE reached_acts (
    life INTEGER NOT NULL, process INTEGER NOT NULL, operation TEXT NOT NULL, effect TEXT NOT NULL,
    earlier INTEGER NOT NULL, via TEXT NOT NULL, gave_name INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (life, process, operation, effect)
) WITHOUT ROWID;
CREATE TABLE reached_moves (
    position INTEGER PRIMARY KEY, earlier INTEGER NOT NULL, via TEXT NOT NULL
);
CREATE TABLE found (
    process INTEGER NOT NULL, operation TEXT NOT NULL, effect TEXT NOT NULL, earlier INTEGER NOT NULL,
    via TEXT NOT NULL, events INTEGER NOT NULL, first_time TEXT NOT NULL, last_time TEXT NOT NULL,
    first_position INTEGER NOT NULL, last_position INTEGER NOT NULL, gave_name INTEGER NOT NULL,
    PRIMARY KEY (process, operation, effect, earlier, via)
) WITHOUT ROWID;
"""

# --- names and lives ---

_FIND_NAME: Final = """
SELECT names.life, names.live, lives.node, lives.started FROM names JOIN lives ON lives.life = names.life
WHERE names.space = :space AND names.name = :name
"""
_ADD_LIFE: Final = """
INSERT INTO lives (life, space, name, node, started, began, linked)
VALUES (:life, :space, :name, :node, :started, :began, :linked)
"""
_SET_NAME: Final = """
INSERT INTO names (space, name, life, live) VALUES (:space, :name, :life, 1)
ON CONFLICT (space, name) DO UPDATE SET life = excluded.life, live = 1
"""
_END_NAME: Final = "UPDATE names SET live = 0 WHERE space = :space AND name = :name"
# A deletion that is left ended the life all the same.
_REVIVE_NAME: Final = """
UPDATE names SET live = 1 WHERE space = :space AND name = :name
AND NOT EXISTS (SELECT 1 FROM acts WHERE acts.life = names.life AND acts.effect = 'delete')
"""

# Below x is the range between x || char(1) and x || char(2), since no name holds a character below char(2). At
# or below x needs both bounds as plain terms: with x itself joined to the range by OR, SQLite reads the space.
_END_AT_OR_BELOW: Final = """
UPDATE names SET live = 0
WHERE space = :space AND name >= :top AND name < :top || char(2) AND (name = :top OR name > :top || char(1))
AND live = 1
"""
_END_BELOW: Final = """
UPDATE names SET live = 0
WHERE space = :space AND name > :top || char(1) AND name < :top || char(2) AND live = 1
"""
_MOVE_AT_OR_BELOW: Final = """
INSERT INTO lives (space, name, node, started, began)
SELECT names.space, :new || substr(names.name, :rest), lives.node, :position, 'rename'
FROM names JOIN lives ON lives.life = names.life
WHERE names.space = :space AND names.name >= :top AND names.name < :top || char(2)
AND (names.name = :top OR names.name > :top || char(1)) AND names.live = 1
AND length(:new || substr(names.name, :rest)) <= :max_length
AND length(:new || substr(names.name, :rest)) - length(replace(:new || substr(names.name, :rest), char(1), ''))
< :max_names
"""
_MOVE_BELOW: Final = """
INSERT INTO lives (space, name, node, started, began)
SELECT names.space, :new || substr(names.name, :rest), lives.node, :position, 'rename'
FROM names JOIN lives ON lives.life = names.life
WHERE names.space = :space AND names.name > :top || char(1) AND names.name < :top || char(2) AND names.live = 1
AND length(:new || substr(names.name, :rest)) <= :max_length
AND length(:new || substr(names.name, :rest)) - length(replace(:new || substr(names.name, :rest), char(1), ''))
< :max_names
"""
_SET_MOVED_NAMES: Final = """
INSERT INTO names (space, name, life, live) SELECT space, name, life, 1 FROM lives WHERE life > :life
ON CONFLICT (space, name) DO UPDATE SET life = excluded.life, live = 1
"""

# --- aliases and moves ---

# The names come as one JSON list, so one statement serves a path of any depth.
_FIND_ALIAS: Final = """
SELECT old, new FROM aliases WHERE space = :space AND old IN (SELECT value FROM json_each(:names))
ORDER BY old DESC LIMIT 1
"""
_DROP_ALIASES: Final = "DELETE FROM aliases WHERE space = :space AND old IN (SELECT value FROM json_each(:names))"
_DROP_ALIASES_AT_OR_BELOW: Final = """
DELETE FROM aliases
WHERE space = :space AND old >= :top AND old < :top || char(2) AND (old = :top OR old > :top || char(1))
"""
_FORWARD_ALIASES: Final = """
UPDATE aliases SET new = :new || substr(new, :rest)
WHERE space = :space AND new >= :top AND new < :top || char(2) AND (new = :top OR new > :top || char(1))
"""
# An alias that would lead to its own old name or below it: what it leads to is an old name again, only longer. One that
# would lead beyond the bounds goes too.
_DROP_LOOPS: Final = """
DELETE FROM aliases
WHERE space = :space AND new >= :top AND new < :top || char(2) AND (new = :top OR new > :top || char(1))
AND (instr(:new || substr(new, :rest) || char(1), old || char(1)) = 1
OR length(:new || substr(new, :rest)) > :max_length
OR length(:new || substr(new, :rest)) - length(replace(:new || substr(new, :rest), char(1), '')) >= :max_names)
"""
# What went to a folder around the old name spells the old name in an older way. An alias that is there already
# belongs to an older file of that spelling. The inner limit keeps a folder with many old names from being read whole.
_ADD_SPELLINGS: Final = """
INSERT INTO aliases (space, old, new, replaced)
SELECT :space, went.old || substr(:top, length(went.new) + 1), :new, went.replaced + 1
FROM json_each(:around) AS folder CROSS JOIN aliases AS went ON went.space = :space AND went.old IN (
SELECT old FROM aliases WHERE space = :space AND new = folder.value ORDER BY replaced, old LIMIT :most)
WHERE instr(:new || char(1), went.old || substr(:top, length(went.new) + 1) || char(1)) <> 1
AND length(went.old || substr(:top, length(went.new) + 1)) <= :max_length
AND length(went.old || substr(:top, length(went.new) + 1))
- length(replace(went.old || substr(:top, length(went.new) + 1), char(1), '')) < :max_names
ORDER BY went.replaced, went.old LIMIT :most
ON CONFLICT (space, old) DO NOTHING
"""
_ADD_ALIAS: Final = """
INSERT INTO aliases (space, old, new, replaced) VALUES (:space, :top, :new, 1)
ON CONFLICT (space, old) DO UPDATE SET new = excluded.new, replaced = 1
"""
_ADD_MOVE: Final = """
INSERT INTO moves (position, space, old, new, old_shown, new_shown, process, operation, time)
VALUES (:position, :space, :top, :new, :old_shown, :new_shown, :process, :operation, :time)
"""
_ADD_ACT: Final = """
INSERT INTO acts
(life, process, operation, effect, events, first_time, last_time, first_position, last_position)
VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
ON CONFLICT (life, process, operation, effect) DO UPDATE SET
events = events + excluded.events, last_time = excluded.last_time, last_position = excluded.last_position
"""

_TAKE_BACK_DELETIONS: Final = "DELETE FROM acts WHERE life = :life AND effect = 'delete' AND operation <> :lasting"
_ADD_MARK: Final = """
INSERT INTO marks
(life, parent_life, process, operation, events, first_time, last_time, first_position, last_position)
VALUES (:life, :parent_life, :process, :operation, 1, :time, :time, :position, :position)
ON CONFLICT (life, parent_life, process, operation) DO UPDATE SET
events = events + 1, last_time = excluded.last_time, last_position = excluded.last_position
"""
_DROP_MARKS: Final = "DELETE FROM marks WHERE life = :life AND operation <> :lasting"
# These two read all marks, but each mark once: a question leaves none behind.
_SETTLE_MARKS: Final = (
    """
INSERT INTO acts
(life, process, operation, effect, events, first_time, last_time, first_position, last_position)
SELECT parent_life, process, operation, 'child', events, first_time, last_time, first_position, last_position
FROM marks WHERE true
ON CONFLICT (life, process, operation, effect) DO UPDATE SET
events = events + excluded.events,
first_time = CASE WHEN excluded.first_position < first_position THEN excluded.first_time ELSE first_time END,
last_time = CASE WHEN excluded.last_position > last_position THEN excluded.last_time ELSE last_time END,
first_position = min(first_position, excluded.first_position),
last_position = max(last_position, excluded.last_position)
""",
    "DELETE FROM marks",
)

# --- questions ---

_CLEAR: Final = ("DELETE FROM reached_acts", "DELETE FROM reached_moves", "DELETE FROM found")

# An act or a move reached twice, by two rules or under two names of the change, stays one row; when only one
# of the ways makes it earlier, it is a cause of the change as it is now.
_REACH_OWN: Final = """
INSERT INTO reached_acts (life, process, operation, effect, earlier, via)
SELECT acts.life, acts.process, acts.operation, acts.effect, lives.node <> :node, ''
FROM lives CROSS JOIN acts ON acts.life = lives.life WHERE lives.space = :space AND lives.name = :name
ON CONFLICT (life, process, operation, effect) DO UPDATE SET earlier = excluded.earlier, via = excluded.via
WHERE excluded.earlier < earlier
"""
_REACH_OTHER_NAMES: Final = """
INSERT INTO reached_acts (life, process, operation, effect, earlier, via)
SELECT acts.life, acts.process, acts.operation, acts.effect, 0, ''
FROM lives CROSS JOIN acts ON acts.life = lives.life WHERE lives.node = :node AND lives.name <> :name
AND acts.effect IN ('create', 'write', 'metadata', 'security', 'link', 'write_back', 'possible')
ON CONFLICT (life, process, operation, effect) DO UPDATE SET earlier = excluded.earlier, via = excluded.via
WHERE excluded.earlier < earlier
"""
_REACH_HIVES: Final = """
INSERT INTO reached_acts (life, process, operation, effect, earlier, via)
SELECT acts.life, acts.process, acts.operation, acts.effect, 0, replace(lives.name, char(1), char(92))
FROM json_each(:keys) AS around CROSS JOIN lives ON lives.space = 'key' AND lives.name = around.value
CROSS JOIN acts ON acts.life = lives.life AND acts.effect = 'hive'
WHERE true
ON CONFLICT (life, process, operation, effect) DO UPDATE SET earlier = excluded.earlier, via = excluded.via
WHERE excluded.earlier < earlier
"""
_REACH_KEY_DELETIONS: Final = """
INSERT INTO reached_acts (life, process, operation, effect, earlier, via)
SELECT acts.life, acts.process, acts.operation, acts.effect, acts.last_position < :started,
replace(lives.name, char(1), char(92))
FROM lives CROSS JOIN acts ON acts.life = lives.life AND acts.effect = 'delete'
WHERE lives.space = 'key' AND lives.name = :key
ON CONFLICT (life, process, operation, effect) DO UPDATE SET earlier = excluded.earlier, via = excluded.via
WHERE excluded.earlier < earlier
"""
# All links made from one life of the existing name are marked, also those that made other names: each act is found
# through that life, so where one of them is found, the one that made this name is found too.
_MARK_NAMING_LINKS: Final = """
UPDATE reached_acts SET gave_name = 1
WHERE life IN (SELECT linked FROM lives WHERE space = :space AND name = :name) AND effect = 'link'
"""
_FIND_LAST_ACT: Final = """
SELECT max(last) FROM (
SELECT max(last_position) AS last FROM acts WHERE life = :life
UNION ALL SELECT max(last_position) FROM marks WHERE parent_life = :life)
"""
# max() of an indexed column reads one row per name, however often the name was moved to.
_FIND_LAST_MOVE: Final = """
SELECT moves.position, moves.old, moves.new FROM moves WHERE moves.position = (
SELECT max((SELECT max(position) FROM moves WHERE space = :space AND new = held.value AND position < :before))
FROM json_each(:names) AS held)
"""
_FIND_TAKEN: Final = """
SELECT 1 FROM lives WHERE space = :space AND name = :name AND began IN ('create', 'link')
AND started > :after AND started < :before LIMIT 1
"""
_REACH_CHAINED_MOVE: Final = """
INSERT INTO reached_moves (position, earlier, via)
SELECT position, 0, CASE WHEN new = :name THEN '' ELSE old_shown || ' -> ' || new_shown END
FROM moves WHERE position = :position
ON CONFLICT (position) DO UPDATE SET earlier = excluded.earlier, via = excluded.via
WHERE excluded.earlier < earlier
"""
_REACH_MOVES_FROM: Final = """
INSERT INTO reached_moves (position, earlier, via)
SELECT position, position < :started, CASE WHEN old = :name THEN '' ELSE old_shown || ' -> ' || new_shown END
FROM moves WHERE space = :space AND old IN (SELECT value FROM json_each(:names))
ON CONFLICT (position) DO UPDATE SET earlier = excluded.earlier, via = excluded.via
WHERE excluded.earlier < earlier
"""
_REACH_MOVES_TO: Final = """
INSERT INTO reached_moves (position, earlier, via)
SELECT position, position < :started, CASE WHEN new = :name THEN '' ELSE old_shown || ' -> ' || new_shown END
FROM moves WHERE space = :space AND new IN (SELECT value FROM json_each(:names))
ON CONFLICT (position) DO UPDATE SET earlier = excluded.earlier, via = excluded.via
WHERE excluded.earlier < earlier
"""
_MERGE_ACTS: Final = """
INSERT INTO found
(process, operation, effect, earlier, via, events, first_time, last_time, first_position, last_position, gave_name)
SELECT acts.process, acts.operation, acts.effect, reached_acts.earlier, reached_acts.via, acts.events,
acts.first_time, acts.last_time, acts.first_position, acts.last_position, reached_acts.gave_name
FROM reached_acts CROSS JOIN acts ON acts.life = reached_acts.life AND acts.process = reached_acts.process
AND acts.operation = reached_acts.operation AND acts.effect = reached_acts.effect
WHERE true
ON CONFLICT (process, operation, effect, earlier, via) DO UPDATE SET
events = events + excluded.events,
first_time = CASE WHEN excluded.first_position < first_position THEN excluded.first_time ELSE first_time END,
last_time = CASE WHEN excluded.last_position > last_position THEN excluded.last_time ELSE last_time END,
first_position = min(first_position, excluded.first_position),
last_position = max(last_position, excluded.last_position),
gave_name = max(gave_name, excluded.gave_name)
"""
# Moves come in ascending position, so the first one of a group keeps the first time and each later one is last.
_MERGE_MOVES: Final = """
INSERT INTO found
(process, operation, effect, earlier, via, events, first_time, last_time, first_position, last_position, gave_name)
SELECT moves.process, moves.operation, 'rename', reached_moves.earlier, reached_moves.via, 1,
moves.time, moves.time, moves.position, moves.position, 0
FROM reached_moves CROSS JOIN moves ON moves.position = reached_moves.position
WHERE true
ORDER BY reached_moves.position
ON CONFLICT (process, operation, effect, earlier, via) DO UPDATE SET
events = events + 1, last_time = excluded.last_time, last_position = excluded.last_position
"""
_READ_FOUND: Final = """
SELECT process, operation, effect, events, first_time, last_time, earlier, via, gave_name FROM found
ORDER BY first_position, effect, operation, process, earlier, via
"""

#: The statements that read or change a whole subtree of names.
RANGE_STATEMENTS: Final = (
    _END_AT_OR_BELOW,
    _END_BELOW,
    _MOVE_AT_OR_BELOW,
    _MOVE_BELOW,
    _DROP_ALIASES_AT_OR_BELOW,
    _DROP_LOOPS,
    _FORWARD_ALIASES,
)
#: Every statement whose cost must not grow with the log.
STATEMENTS: Final = (
    *RANGE_STATEMENTS,
    _FIND_NAME,
    _END_NAME,
    _REVIVE_NAME,
    _TAKE_BACK_DELETIONS,
    _DROP_MARKS,
    _SET_MOVED_NAMES,
    _FIND_ALIAS,
    _DROP_ALIASES,
    _ADD_SPELLINGS,
    _REACH_OWN,
    _REACH_OTHER_NAMES,
    _REACH_HIVES,
    _REACH_KEY_DELETIONS,
    _MARK_NAMING_LINKS,
    _FIND_LAST_ACT,
    _FIND_LAST_MOVE,
    _FIND_TAKEN,
    _REACH_CHAINED_MOVE,
    _REACH_MOVES_FROM,
    _REACH_MOVES_TO,
    _MERGE_ACTS,
    _MERGE_MOVES,
)

_FILE: Final = SubjectKind.FILE
_KEY: Final = SubjectKind.KEY
_VALUE: Final = SubjectKind.VALUE


class _Life(NamedTuple):
    """The last life of a name."""

    life: int
    live: bool
    node: int
    started: int


#: What a question uses for a name the log never had: no node equals 0 and nothing lies before position 0.
_NO_LIFE: Final = _Life(life=0, live=False, node=0, started=0)


@dataclass(slots=True)
class _Known:
    """A name of the log in memory: the name it goes by now, its last life and the last life of what it lies in."""

    subject: Subject
    life: int
    live: bool
    parent_life: int | None = None


@dataclass(slots=True)
class _Waiting:
    """The events of one act that are not written yet."""

    events: int
    first_time: str
    last_time: str
    first_position: int
    last_position: int


_ActKey = tuple[int, int, str, ChangeEffect]


def _alias_space(kind: SubjectKind) -> SubjectKind:
    """Return whose moves carry a name of *kind* along: a value moves only with its key."""
    return _FILE if kind == _FILE else _KEY


def _parent(subject: Subject) -> Subject | None:
    """Return the folder or key *subject* lies in, None at the top."""
    name = next(ancestors(subject.key), None)
    return None if name is None else Subject(_alias_space(subject.kind), name)


def _around(subject: Subject) -> list[str]:
    """Return the names of the folders or keys *subject* lies in."""
    return list(ancestors(subject.key))


def _holders(subject: Subject) -> list[str]:
    """Return the names whose move or alias takes *subject* along: itself, unless a value, and all above it."""
    return ([] if subject.kind == _VALUE else [subject.key]) + _around(subject)


def _as_list(names: Sequence[str]) -> str:
    """Return *names* as the JSON list a statement takes. Escapes would make it up to six times as long."""
    return json.dumps(names, ensure_ascii=False)


def _keys_around(asked: RowSubject) -> list[str]:
    """Return the names around *asked*, of the key first in which a value lies.

    A value's own name can hold the separator, so its key is not the text before the last one.
    """
    if asked.value_key is None:
        return list(ancestors(asked.subject.key))
    return [asked.value_key.key, *ancestors(asked.value_key.key)]


class TraceStore:
    """A :class:`~sysdelta.application.ports.Trace` in the file *partial*.

    The caller makes the file (:func:`~sysdelta.adapters.store.connection.create_partial`) and deletes it after
    :meth:`close`; leaving the ``with`` block closes it too. After an error the store holds no usable state.
    """

    def __init__(self, partial: Path) -> None:
        self._path = partial
        self._connection = create_store(partial, TRACE_SCHEMA)
        try:
            self._connection.execute(f"PRAGMA cache_size=-{_CACHE_SIZE_KIB}")
        except sqlite3.Error as exc:
            self.close()
            raise store_error(exc, partial) from exc
        self._position = 0
        self._last_life = 0
        self._has_aliases = False
        self._known: dict[Subject, _Known] = {}
        self._waiting: dict[_ActKey, _Waiting] = {}
        self._asked: tuple[RowSubject, ...] | None = None
        #: Counts the questions and the events between them, so an iteration can tell that it was overtaken.
        self._turn = 0

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def close(self) -> None:
        """Close the file; a second call does nothing."""
        self._connection.close()

    def record(self, event: TracedEvent) -> None:
        """Take the next effect of the log.

        Raises:
            ValueError: A RENAME or LINK without the new name.
            StoreAccessError: The file cannot be written.
        """
        self._advance()
        try:
            match event.effect:
                case ChangeEffect.CREATE:
                    self._create(event)
                case ChangeEffect.DELETE:
                    self._delete(event)
                case ChangeEffect.RENAME:
                    self._rename(event)
                case ChangeEffect.LINK:
                    self._link(event)
                case _:
                    self._touch(event)
        except sqlite3.Error as exc:
            raise store_error(exc, self._path) from exc

    def take_back_deletion(self, subject: Subject) -> None:
        """Take the next event of the log, which takes back the marks that would delete the file *subject*.

        It changes nothing when the last life of the name goes on or did not end by such a mark.

        Raises:
            StoreAccessError: The file cannot be written.
        """
        self._advance()
        try:
            self._take_back(self._resolved(subject))
        except sqlite3.Error as exc:
            raise store_error(exc, self._path) from exc

    def acts_on(self, subjects: Sequence[RowSubject]) -> Iterator[Act]:
        """Yield what was done to the change that has all the names *subjects*, the first events first.

        Raises:
            RuntimeError: An event or a question for another change came while this one was being read.
            StoreAccessError: The file cannot be read.
        """
        asked = tuple(subjects)
        try:
            if self._asked != asked:
                self._turn += 1
                self._ask(asked)
                self._asked = asked
            cursor = self._connection.execute(_READ_FOUND)
        except sqlite3.Error as exc:
            raise store_error(exc, self._path) from exc
        turn = self._turn
        for row in fetched_rows(cursor, self._path):
            process, operation, effect, events, first_time, last_time, earlier, via, gave_name = row
            yield Act(
                process_id=process,
                operation=operation,
                effect=ChangeEffect(effect),
                events=events,
                first_time=first_time,
                last_time=last_time,
                earlier=bool(earlier),
                via=via or None,
                gave_name=bool(gave_name),
            )
            if self._turn != turn:
                raise RuntimeError("the acts of a change were read on after an event or another question")

    # --- taking events ---

    def _advance(self) -> None:
        """Count the next event; the answer to the last question holds no longer."""
        self._position += 1
        self._turn += 1
        self._asked = None

    def _run(self, sql: str, **values: object) -> sqlite3.Cursor:
        return self._connection.execute(sql, values)

    def _touch(self, event: TracedEvent) -> None:
        """Count an event that moves no name; only the WRITE of a deleted value makes a new life."""
        known = self._known.get(event.subject) or self._learn(event.subject)
        if event.effect == ChangeEffect.WRITE and known.subject.kind == _VALUE:
            if not known.live:
                life = self._begin(known.subject, began="write", started=self._position)
                # The value can be known by an old name of its key too, and that entry still holds the ended life.
                self._known.clear()
                known = self._known[event.subject] = _Known(known.subject, life, live=True)
            if known.parent_life is None:
                parent = _parent(known.subject)
                known.parent_life = 0 if parent is None else self._current(parent).life
            if known.parent_life:
                self._count(known.parent_life, event, ChangeEffect.CHILD)
        self._count(known.life, event, event.effect)

    def _create(self, event: TracedEvent) -> None:
        self._names_change()
        subject = self._made(event.subject)
        self._count(self._begin(subject, began="create", started=self._position), event, ChangeEffect.CREATE)
        self._count_child(event, subject)

    def _delete(self, event: TracedEvent) -> None:
        self._names_change()
        subject = self._resolved(event.subject)
        life = self._current(subject).life
        self._count(life, event, ChangeEffect.DELETE)
        self._run(_END_NAME, space=subject.kind, name=subject.key)
        if subject.kind == _FILE:
            self._mark(event, subject, life)
            return
        if subject.kind == _KEY:
            self._end_tree(subject)
        self._count_child(event, subject)

    def _mark(self, event: TracedEvent, subject: Subject, life: int) -> None:
        """Note what the deletion of the file *subject* in its *life* means for the folder it lies in."""
        parent = _parent(subject)
        if parent is None:
            return
        self._run(
            _ADD_MARK,
            life=life,
            parent_life=self._current(parent).life,
            process=event.process_id,
            operation=bindable(event.operation),
            time=bindable(event.time),
            position=self._position,
        )

    def _take_back(self, subject: Subject) -> None:
        """Let the last life of the file *subject* go on when only marks that can be taken back ended it."""
        last = self._find(subject)
        # A life that goes on has no deletion to undo; most logs say so for every file they close.
        if last is None or last.live:
            return
        if self._replaced_at(last, _FILE, _holders(subject), before=self._position) is not None:
            return
        self._names_change()
        if self._run(_TAKE_BACK_DELETIONS, life=last.life, lasting=OPENING).rowcount:
            self._run(_DROP_MARKS, life=last.life, lasting=OPENING)
            self._run(_REVIVE_NAME, space=subject.kind, name=subject.key)

    def _rename(self, event: TracedEvent) -> None:
        self._names_change()
        named, new_shown = _new_name(event)
        old = self._resolved(event.subject)
        new = old if named == event.subject else self._given(event.subject, old=old, new=named)
        if new == old:
            self._count(self._current(old).life, event, ChangeEffect.METADATA)
            self._count_child(event, old)
            return
        move = {"space": old.kind, "top": old.key, "new": new.key, "rest": len(old.key) + 1, **_BOUNDS}
        self._run(
            _ADD_MOVE,
            **move,
            position=self._position,
            old_shown=bindable(event.shown_path),
            new_shown=bindable(new_shown),
            process=event.process_id,
            operation=bindable(event.operation),
            time=bindable(event.time),
        )
        self._end_tree(new)
        if not self._current(old).live:
            self._begin(old, began="seen", started=0)
        self._move_tree(old, move)
        self._run(_DROP_ALIASES_AT_OR_BELOW, space=new.kind, top=new.key)
        if not is_at_or_below(new.key, old.key):
            self._lead_on(old, move)
        self._count_child(event, old)
        if _parent(new) != _parent(old):
            self._count_child(event, new)

    def _lead_on(self, old: Subject, move: Mapping[str, object]) -> None:
        """Let the name *old*, its older spellings and what led to it lead to the new name of *move*."""
        if self._has_aliases:
            self._run(_ADD_SPELLINGS, **move, around=_as_list(_around(old)), most=_SPELLINGS_MAX)
            self._run(_DROP_LOOPS, **move)
            self._run(_FORWARD_ALIASES, **move)
        self._run(_ADD_ALIAS, **move)
        self._has_aliases = True

    def _link(self, event: TracedEvent) -> None:
        self._names_change()
        named, _ = _new_name(event)
        existing = self._resolved(event.subject)
        new = self._given(event.subject, old=existing, new=named)
        life = self._current(existing)
        self._count(life.life, event, ChangeEffect.LINK)
        # A link of a name to itself makes no name.
        linked = None if new == existing else life.life
        self._begin(new, began="link", started=self._position, node=life.node, linked=linked)
        self._count_child(event, new)

    # --- names ---

    def _names_change(self) -> None:
        """Forget what is known of names, which the event is about to change."""
        self._flush()
        self._known.clear()

    def _learn(self, subject: Subject) -> _Known:
        """Look a name of the log up and keep it in memory."""
        now = self._resolved(subject)
        life = self._current(now)
        if len(self._known) >= _KNOWN_NAMES_MAX:
            self._known.clear()
        known = _Known(now, life.life, life.live)
        self._known[subject] = known
        return known

    def _aliased(self, subject: Subject, holders: Callable[[Subject], list[str]]) -> Subject:
        """Return *subject* with the longest of its *holders* that is an old name replaced, until none is one."""
        if not self._has_aliases:
            return subject
        space = _alias_space(subject.kind)
        for _ in range(_ALIAS_STEPS_MAX):
            names = _as_list(holders(subject))
            row: tuple[str, str] | None = self._run(_FIND_ALIAS, space=space, names=names).fetchone()
            if row is None or is_at_or_below(row[1], row[0]):
                break
            leads_to = row[1] + subject.key[len(row[0]) :]
            if is_beyond_bounds(leads_to):
                break
            subject = Subject(subject.kind, leads_to)
        return subject

    def _resolved(self, subject: Subject) -> Subject:
        """Return the name under which the thing the log calls *subject* goes now."""
        return self._aliased(subject, _holders)

    def _made(self, subject: Subject) -> Subject:
        """Return the name a thing just made under *subject* goes by, which is an old name no longer.

        A file is made by its full path, so the folders in it exist again too. A key is made relative to an
        open key, and the log can still call that by its old name.
        """
        if subject.kind == _FILE:
            if self._has_aliases:
                self._run(_DROP_ALIASES, space=_FILE, names=_as_list(_around(subject)))
            self._drop_aliases(subject)
            return subject
        made = self._aliased(subject, _around)
        self._drop_aliases(subject, made)
        return made

    def _given(self, named: Subject, *, old: Subject, new: Subject) -> Subject:
        """Return the name that a rename or link of *named*, which goes by *old* now, gives with *new*.

        A new name beside the old one stays beside it, also when the log calls their folder by an old name.
        """
        if _parent(named) != _parent(new) or old == named:
            return self._made(new)
        old_folder, new_folder = (len(subject.key.rpartition(SEPARATOR)[0]) for subject in (old, new))
        given = Subject(new.kind, old.key[:old_folder] + new.key[new_folder:])
        if is_beyond_bounds(given.key):
            return self._made(new)
        self._drop_aliases(new, given)
        return given

    def _drop_aliases(self, *made: Subject) -> None:
        """Let the names *made* and those below them be old names no longer."""
        if self._has_aliases:
            for subject in made:
                self._run(_DROP_ALIASES_AT_OR_BELOW, space=subject.kind, top=subject.key)

    def _find(self, subject: Subject) -> _Life | None:
        """Return the last life of the name *subject*, None when it has none."""
        row = self._run(_FIND_NAME, space=subject.kind, name=subject.key).fetchone()
        return None if row is None else _Life(row[0], bool(row[1]), row[2], row[3])

    def _current(self, subject: Subject) -> _Life:
        """Return the life an event under the name *subject* belongs to, which begins now when there is none yet."""
        found = self._find(subject)
        started = 0
        if found is not None:
            arrived = self._replaced_at(found, _alias_space(subject.kind), _holders(subject), before=self._position)
            if arrived is None:
                return found
            started = arrived
        life = self._begin(subject, began="seen", started=started)
        return _Life(life, live=True, node=life, started=started)

    def _begin(
        self, subject: Subject, *, began: str, started: int, node: int | None = None, linked: int | None = None
    ) -> int:
        """Give the name *subject* a new life, of a file of its own unless *node* is given; return its number.

        *linked* is the life of the existing name when a link made this one.
        """
        self._last_life += 1
        life = self._last_life
        name = {"space": subject.kind, "name": subject.key, "life": life}
        self._run(_ADD_LIFE, **name, node=node or life, started=started, began=began, linked=linked)
        self._run(_SET_NAME, **name)
        return life

    def _end_tree(self, top: Subject) -> None:
        """End the names at or below *top*, for a key the values in it and below too."""
        self._run(_END_AT_OR_BELOW, space=top.kind, top=top.key)
        if top.kind == _KEY:
            self._run(_END_BELOW, space=_VALUE, top=top.key)

    def _move_tree(self, old: Subject, move: Mapping[str, object]) -> None:
        """Give what lives at or below *old* its new names, for a key the values in it and below too."""
        before = self._last_life
        self._last_life += self._run(_MOVE_AT_OR_BELOW, **move, position=self._position).rowcount
        if old.kind == _KEY:
            below = {**move, "space": _VALUE}
            self._last_life += self._run(_MOVE_BELOW, **below, position=self._position).rowcount
        self._end_tree(old)
        self._run(_SET_MOVED_NAMES, life=before)

    # --- acts ---

    def _count(self, life: int, event: TracedEvent, effect: ChangeEffect) -> None:
        key = (life, event.process_id, event.operation, effect)
        waiting = self._waiting.get(key)
        if waiting is not None:
            waiting.events += 1
            waiting.last_time = event.time
            waiting.last_position = self._position
            return
        if len(self._waiting) >= _WAITING_ACTS_MAX:
            self._flush()
        self._waiting[key] = _Waiting(1, event.time, event.time, self._position, self._position)

    def _count_child(self, event: TracedEvent, subject: Subject) -> None:
        """Count the event for the folder or key *subject* lies in."""
        parent = _parent(subject)
        if parent is not None:
            self._count(self._current(parent).life, event, ChangeEffect.CHILD)

    def _flush(self) -> None:
        if self._waiting:
            self._connection.executemany(_ADD_ACT, self._waiting_rows())
            self._waiting.clear()

    def _waiting_rows(self) -> Iterator[tuple[object, ...]]:
        for (life, process, operation, effect), act in self._waiting.items():
            times = bindable(act.first_time), bindable(act.last_time)
            positions = act.first_position, act.last_position
            yield (life, process, bindable(operation), effect, act.events, *times, *positions)

    # --- answering ---

    def _ask(self, asked: tuple[RowSubject, ...]) -> None:
        """Fill ``found`` with what was done to the change that has the names *asked*."""
        self._flush()
        for sql in (*_SETTLE_MARKS, *_CLEAR):
            self._run(sql)
        for one in asked:
            if is_beyond_bounds(one.subject.key):
                continue
            last = self._find(one.subject) or _NO_LIFE
            self._reach_acts(one, last)
            self._reach_chain(one)
            self._reach_moves(one, last)
        self._run(_MERGE_ACTS)
        self._run(_MERGE_MOVES)

    def _reach_acts(self, asked: RowSubject, last: _Life) -> None:
        """Rules a, b and e of the module docstring."""
        subject = asked.subject
        space, names = _alias_space(subject.kind), _moved_with(asked)
        replaced = self._replaced_at(last, space, names, before=self._position + 1) is not None
        node = _NO_LIFE.node if replaced else last.node
        self._run(_REACH_OWN, space=subject.kind, name=subject.key, node=node)
        if last.live:
            self._run(_REACH_OTHER_NAMES, node=last.node, name=subject.key)
        self._run(_MARK_NAMING_LINKS, space=subject.kind, name=subject.key)
        if subject.kind != _FILE:
            self._run(_REACH_HIVES, keys=_as_list(_keys_around(asked)))
        if asked.value_key is not None:
            self._run(_REACH_KEY_DELETIONS, key=asked.value_key.key, started=last.started)

    def _replaced_at(self, last: _Life, space: SubjectKind, names: list[str], *, before: int) -> int | None:
        """Return the position of the move to one of *names* that brought something else after the life *last* ended.

        The last act decides beside the start: a life first seen after an older move starts at 0, and one that a
        rename began can have no act.
        """
        if last.live:
            return None
        move = self._last_move(space, names, before=before)
        if move is None or move[0] <= last.started:
            return None
        self._flush()
        acted: int | None = self._run(_FIND_LAST_ACT, life=last.life).fetchone()[0]
        return None if acted is not None and acted >= move[0] else move[0]

    def _last_move(self, space: SubjectKind, names: list[str], *, before: int) -> tuple[int, str, str] | None:
        """Return position, old and new name of the last move to one of *names* before the position *before*."""
        row: tuple[int, str, str] | None
        row = self._run(_FIND_LAST_MOVE, space=space, names=_as_list(names), before=before).fetchone()
        return row

    def _reach_chain(self, asked: RowSubject) -> None:
        """Rule c of the module docstring."""
        space, kind = _alias_space(asked.subject.kind), asked.subject.kind
        name, around = asked.subject.key, _moved_with(asked)
        before = self._position + 1
        for _ in range(_CHAIN_MAX):
            move = self._last_move(space, around, before=before)
            if move is None:
                return
            position, old, new = move
            if self._taken(kind, name, position, before) or self._taken(space, new, position, before):
                return
            self._run(_REACH_CHAINED_MOVE, position=position, name=asked.subject.key)
            name, before = old + name[len(new) :], position
            if is_beyond_bounds(name):
                return
            around = _names_from(old + around[0][len(new) :])

    def _taken(self, space: SubjectKind, name: str, after: int, before: int) -> bool:
        """Tell whether another file took the name *name* between two positions."""
        return self._run(_FIND_TAKEN, space=space, name=name, after=after, before=before).fetchone() is not None

    def _reach_moves(self, asked: RowSubject, last: _Life) -> None:
        """Rule d of the module docstring."""
        space, names = _alias_space(asked.subject.kind), _as_list(_moved_with(asked))
        for sql in (_REACH_MOVES_FROM, _REACH_MOVES_TO):
            self._run(sql, space=space, names=names, name=asked.subject.key, started=last.started)


def _names_from(name: str) -> list[str]:
    """Return *name* and the names around it."""
    return [name, *ancestors(name)]


def _moved_with(asked: RowSubject) -> list[str]:
    """Return the names whose move takes *asked* along: the key of a value, else its own, and those around it."""
    return _names_from((asked.value_key or asked.subject).key)


def _new_name(event: TracedEvent) -> tuple[Subject, str]:
    """Return the new name of a rename or link and that name as the log writes it."""
    if event.new_subject is None or event.new_shown_path is None:
        raise ValueError(f"{event.operation}: a rename or link needs the new name")
    return event.new_subject, event.new_shown_path


__all__ = ["RANGE_STATEMENTS", "STATEMENTS", "TRACE_SCHEMA", "TraceStore"]
