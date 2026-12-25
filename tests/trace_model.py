r"""A file system in plain Python that says which writes went into which file, to compare a trace with.

It follows files by identity, not by name, and writes the log a watcher would have seen into a trace. Two folders
with two files each are there before the log starts, so their first event is no CREATE. Some writes go through a
handle opened earlier: the log calls the file by the name it had then.

One shape is left out, because a trace gets it wrong: a folder with a file ``b`` moves away, another folder with a
``b`` the log has not named yet comes in its place, and then something is done to the new ``b``. The trace counts that
for the old ``b``. So nothing is done to a file the log has not named while it has a name the log has used.

Imported by bare name (``pythonpath`` in pyproject puts ``tests/`` on ``sys.path``).
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from trace_log import file

if TYPE_CHECKING:
    import random

    from trace_log import TraceLog

__all__ = ["MODELLED", "ModelledFiles"]

#: The operations a run counts in ``ModelledFiles.done``.
MODELLED = (
    "create",
    "write",
    "write by handle",
    "write by old name",
    "rename",
    "rename folder",
    "delete",
    "link",
    "make folder",
)

Path = tuple[str, ...]

_FOLDERS = ("d", "e", "g", "i", "j")
_FILES = ("a", "b", "c", "h")


@dataclass
class _Handle:
    """An open file: the name it was opened by, its name now, and the old name of what first moved it away."""

    opened_as: Path
    identity: int
    now: Path
    moved: Path | None = None

    def move(self, old: Path, new: Path) -> None:
        """Follow the move of *old*."""
        if old in _around(self.now):
            self.now = new + self.now[len(old) :]
            self.moved = self.moved or old


def _around(path: Path) -> list[Path]:
    """Return *path* and the folders it lies in."""
    return [path[:length] for length in range(1, len(path) + 1)]


@dataclass
class ModelledFiles:
    """Runs random operations on its files and records each in *log*."""

    log: TraceLog
    random: random.Random
    files: dict[Path, int] = field(default_factory=dict[Path, int])
    folders: set[Path] = field(default_factory=set[Path])
    writes: dict[int, Counter[int]] = field(default_factory=dict[int, Counter[int]])
    handles: list[_Handle] = field(default_factory=list[_Handle])
    #: The names the log has used, and the files it has named.
    used: set[Path] = field(default_factory=set[Path])
    named: set[int] = field(default_factory=set[int])
    #: How often each operation ran, so a test can tell that the model did what it is for.
    done: Counter[str] = field(default_factory=Counter[str])

    def __post_init__(self) -> None:
        for folder in _FOLDERS[:2]:
            self.folders.add((folder,))
            for name in _FILES[:2]:
                self._new_file((folder, name))

    def step(self) -> None:
        """Run one operation; one that is not possible now does nothing."""
        often = (self._write, self._open, self._write_by_handle, self._write_by_handle, self._rename)
        folders = (self._rename_folder, self._rename_folder, self._make_folder)
        self.random.choice((*often, *often, *folders, self._create, self._delete, self._link))()
        self.used.update(path for path, one in self.files.items() if one in self.named)

    def written(self, path: Path) -> Counter[int]:
        """Return how often each process wrote the file that is at *path* now."""
        return self.writes[self.files[path]]

    # --- operations ---

    def _create(self) -> None:
        path = self._some_path()
        if path is not None:
            self._new_file(path)
            self.named.add(self.files[path])
            self.log.create(self._process(), file("\\".join(path)))
            self._name_taken(path)
            self.done["create"] += 1

    def _write(self) -> None:
        path = self._some_file()
        if path is not None:
            self._written_by(self.files[path], path)
            self.done["write"] += 1

    def _open(self) -> None:
        path = self._some_file()
        if path is not None:
            self.handles.append(_Handle(path, self.files[path], path))

    def _write_by_handle(self) -> None:
        if self.handles:
            handle = self.random.choice(self.handles)
            if not self._is_mistaken(handle.now):
                self._written_by(handle.identity, handle.opened_as)
                self.done["write by old name" if handle.moved else "write by handle"] += 1

    def _rename(self) -> None:
        old, new = self._some_file(), self._some_path()
        if old is not None and new is not None and old != new:
            self.log.rename(self._process(), file("\\".join(old)), file("\\".join(new)))
            self._leave(new)
            self.used.add(old)
            self.files[new] = self.files.pop(old)
            self.named.add(self.files[new])
            self._moved(old, new)
            self._name_taken(new)
            self.done["rename"] += 1

    def _rename_folder(self) -> None:
        old, new = self.random.choice(sorted(self.folders)), (self.random.choice(_FOLDERS),)
        if new not in self.folders:
            self.log.rename(self._process(), file(old[0]), file(new[0]))
            self.folders.remove(old)
            self.folders.add(new)
            self.files = {new + path[1:] if path[:1] == old else path: one for path, one in self.files.items()}
            self._moved(old, new)
            self._name_taken(new)
            self.done["rename folder"] += 1

    def _delete(self) -> None:
        path = self._some_file()
        if path is not None:
            self.log.delete(self._process(), file("\\".join(path)))
            self._leave(path)
            self.used.add(path)
            del self.files[path]
            self.done["delete"] += 1

    def _link(self) -> None:
        old, new = self._some_file(), self._some_path()
        if old is not None and new is not None and new not in self.files:
            self.log.link(self._process(), file("\\".join(old)), file("\\".join(new)))
            self.files[new] = self.files[old]
            self.named.add(self.files[new])
            self._name_taken(new)
            self.done["link"] += 1

    def _make_folder(self) -> None:
        path = (self.random.choice(_FOLDERS),)
        if path not in self.folders:
            self.log.create(self._process(), file(path[0]))
            self.folders.add(path)
            self._name_taken(path)
            self.done["make folder"] += 1

    # --- the state ---

    def _process(self) -> int:
        return self.random.randint(1, 6)

    def _some_file(self) -> Path | None:
        path = self.random.choice(sorted(self.files)) if self.files else None
        return None if path is None or self._is_mistaken(path) else path

    def _is_mistaken(self, path: Path) -> bool:
        """Tell whether a trace would take the file at *path* for an older one of that name."""
        return path in self.used and self.files[path] not in self.named

    def _some_path(self) -> Path | None:
        return (*self.random.choice(sorted(self.folders)), self.random.choice(_FILES))

    def _new_file(self, path: Path) -> None:
        self._leave(path)
        self.files[path] = len(self.writes)
        self.writes[len(self.writes)] = Counter()

    def _written_by(self, identity: int, named: Path) -> None:
        process = self._process()
        self.log.write(process, file("\\".join(named)))
        self.writes[identity][process] += 1
        self.named.add(identity)

    def _leave(self, path: Path) -> None:
        """Close the handles opened by a name whose file goes away: the log could not tell what they write to."""
        gone = self.files.get(path)
        self.handles = [handle for handle in self.handles if handle.identity != gone]

    def _moved(self, old: Path, new: Path) -> None:
        for handle in self.handles:
            handle.move(old, new)

    def _name_taken(self, path: Path) -> None:
        """Close the handles whose old name can mean another file now that *path* is there.

        That is an old name on the way to *path*, and one below it: a folder can bring a file of that name along.
        """
        taken = _around(path)
        self.handles = [
            one
            for one in self.handles
            if one.moved is None or (one.moved not in taken and path not in _around(one.moved))
        ]
