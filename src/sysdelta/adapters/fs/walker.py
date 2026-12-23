"""The scandir walker: one :class:`~sysdelta.domain.records.FileRecord` per entry below a root.

The walk is iterative and streams each directory from :func:`os.scandir`. It holds the stack of
pending directories (at most the sibling directories along the current path), one open
``scandir`` iterator and the owner and group name caches; nothing grows with the number of
files. It never follows a symlink or a Windows junction below the root, and it lists a
directory only while its path still names the directory it described (same device and inode),
so a directory swapped for a link or another directory during the walk is not entered.

A directory's row is yielded after its listing has ended, so an error that ends the listing
part-way (a disk error on one entry, a directory removed while it is read) can still be set on
it: the entries read before the error are kept, and the walk goes on with the other directories.

Exclude rules have ``.gitignore`` syntax and are evaluated with :class:`igittigitt.IgnoreParser`.
The root's case setting alone decides whether a rule matches without regard to case, on every OS:
on a case-insensitive root the rules and the candidate paths are case-folded first, and the parser
itself always compares case (``fold_case=False``), since its own default folds case on macOS and
Windows whatever the root says.

Example:
    >>> walker = make_walker()
    >>> callable(walker)
    True
"""

from __future__ import annotations

import contextlib
import errno
import hashlib
import os
import stat
import sys
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Final

from igittigitt import IgnoreParser

from ...application.models import WalkedEntry
from ...domain.acl import format_posix_acl
from ...domain.enums import Capability, EntryKind, OwnRole
from ...domain.paths import own_name_key, partial_owner, safe_text
from ...domain.records import FileRecord, OwnEntry
from ...domain.volatile import DEFAULT_EXCLUDE_PATTERNS, PSEUDO_FS_PATTERNS, PSEUDO_FS_TYPES
from .mountinfo import devices_of_types, read_mount_table

if sys.platform != "win32":
    import grp
    import pwd

if TYPE_CHECKING:
    from collections.abc import Callable, Generator, Iterable, Iterator

    from ...application.models import WalkPlan
    from ...application.ports import ReportingWalkFiles
    from ...domain.records import RootInfo

    #: Returns the device of the entry at a path from its stat result.
    DeviceOf = Callable[[str, os.stat_result], int]
    #: Lists the directory at a path that must still have the given ``(st_dev, st_ino)``; an
    #: ``OSError`` may come when it is opened or from any later entry. Only an entry's ``name``
    #: is read, never its ``path``.
    ListDirectory = Callable[[str, tuple[int, int]], Generator[os.DirEntry[str]]]

#: The extended attribute that holds a file's POSIX access ACL on Linux.
POSIX_ACL_XATTR: Final = "system.posix_acl_access"

_ROOT_REL_PATH: Final = "."

#: Opening a directory for listing; both flags are POSIX-only and unused on Windows.
_O_DIRECTORY: Final = getattr(os, "O_DIRECTORY", 0)
_O_CLOEXEC: Final = getattr(os, "O_CLOEXEC", 0)


class DirectoryChangedError(OSError):
    """The directory at a path is no longer the one whose row was recorded, so it is not listed.

    Something replaced it between its parent's listing and its own: a symlink or junction now
    pointing elsewhere, or another directory moved into its place. Listing it would put entries
    from outside the root, or from another directory, under the recorded row.
    """


@dataclass(frozen=True, slots=True)
class _Pending:
    """A directory whose row waits until ``scandir`` has been tried on it.

    ``identity`` is its ``(st_dev, st_ino)`` when it was described; it is listed only if the
    path still names that directory.
    """

    os_path: str
    raw_rel: str
    record: FileRecord
    identity: tuple[int, int]


@dataclass(frozen=True, slots=True)
class _SelfFile:
    """A file the walk must leave out: its name and the identity of the directory holding it.

    ``name`` is compared (case-folded on a case-insensitive root); ``path`` is the skip path as
    the plan gives it and ``spelling`` its last part as given, for :func:`_report_self_paths` and
    for :func:`_names_the_own_file`, which takes only that exact name without a further look.
    ``is_partial`` tells the run's partial file from the output it becomes.
    """

    name: str
    directory: tuple[int, int]
    path: str
    spelling: str
    is_partial: bool


@dataclass(slots=True)
class _ListedOutput:
    """What one listing shows of the output: how many of its entries are the output, and the last one's name."""

    count: int = 0
    raw_rel: str = ""


@dataclass(frozen=True, slots=True)
class _Sources:
    """Where a walk learns devices, directory listings and mounts (see :func:`make_walker`)."""

    device_of: DeviceOf
    list_directory: ListDirectory
    mount_table: Callable[[], Iterable[str]]


@dataclass(frozen=True, slots=True)
class _Reports:
    """The callbacks a walk reports through, besides the entries it yields (see ``WalkFiles``)."""

    on_boundary: Callable[[str], None]
    on_self_path: Callable[[str, str], None]
    on_own_entry: Callable[[OwnEntry], None]


@dataclass(frozen=True, slots=True)
class _Acl:
    hash: str | None = None
    text: str | None = None


@dataclass(frozen=True, slots=True)
class _Ownership:
    mode: int | None = None
    uid: int | None = None
    gid: int | None = None
    owner: str | None = None
    group: str | None = None
    ctime_ns: int | None = None


@dataclass(frozen=True, slots=True)
class _WinFields:
    win_attributes: int | None = None
    reparse_tag: int | None = None


class _NameCache:
    """Owner and group names, looked up once per id."""

    def __init__(self) -> None:
        self._users: dict[int, str | None] = {}
        self._groups: dict[int, str | None] = {}

    def user(self, uid: int) -> str | None:
        if uid not in self._users:
            self._users[uid] = _user_name(uid)
        return self._users[uid]

    def group(self, gid: int) -> str | None:
        if gid not in self._groups:
            self._groups[gid] = _group_name(gid)
        return self._groups[gid]


@dataclass(frozen=True, slots=True, kw_only=True)
class _Walk:
    """Everything one walk of one root needs."""

    root: RootInfo
    plan: WalkPlan
    parser: IgnoreParser
    device_of: DeviceOf
    list_directory: ListDirectory
    root_device: int
    pseudo_devices: frozenset[int]
    names: _NameCache
    on_boundary: Callable[[str], None]
    on_self_path: Callable[[str, str], None]
    on_own_entry: Callable[[OwnEntry], None]
    self_files: tuple[_SelfFile, ...]

    def fold(self, name: str) -> str:
        """*name* as the root compares it: case-folded on a case-insensitive root."""
        return name.casefold() if self.root.case_insensitive else name

    def self_file_at(self, os_path: str) -> _SelfFile | None:
        """The one of the plan's skip paths that the entry at *os_path* is, by name and identity, or None.

        The skip paths are the run's own output and its own partial file. Any other name, one
        shaped like a partial file of the output (``<output>.<16 hex>.partial``) included, is
        recorded: whoever may write into a root could otherwise hide a file from the snapshot by
        giving it such a name, and a leftover of an earlier run is grouped as ``self`` by ``diff``
        instead. Names are compared by :func:`~sysdelta.domain.paths.own_name_key`, so an output
        the filesystem lists in another Unicode form or case than the one the user typed still
        matches; excludes compare exactly. A name that matches only in that folded form is the
        own file only when it is the same file (:func:`_names_the_own_file`): on a filesystem
        that compares case or Unicode form it is another file, which is recorded. The directory
        and the entry are looked up only when the name matches, which is rare, so a walk pays
        one to three ``stat`` calls per such entry and nothing for the others.
        """
        parent, name = os.path.split(os_path)
        folded = own_name_key(name, case_insensitive=self.root.case_insensitive)
        matches = [item for item in self.self_files if item.name == folded]
        if not matches:
            return None
        directory = _directory_identity(parent)
        found = (item for item in matches if item.directory == directory and _names_the_own_file(item, name, os_path))
        return next(found, None)

    def report_output_folder(self, raw_rel: str, identity: tuple[int, int]) -> None:
        """Report the directory *raw_rel* and the output in it, when *identity* is the output's folder.

        The output is reported under the name the caller gave: it may not exist yet, and a
        directory that is not entered or cannot be listed never shows it.
        """
        for item in self.self_files:
            if item.directory == identity and not item.is_partial:
                self.on_own_entry(_own_entry(raw_rel, OwnRole.FOLDER))
                self.on_own_entry(_own_entry(_raw_below(raw_rel, item.spelling), OwnRole.FILE))

    def note_self_file(self, item: _SelfFile, raw_rel: str, listed: _ListedOutput) -> None:
        """Take from a listing that shows the skip path *item* as *raw_rel* how it spells the output.

        The partial file exists before the output does, so it shows the output's name in the
        directory's own spelling. An entry that is an existing output is only noted in *listed*,
        because its name says nothing until the listing has ended (:meth:`report_listed_output`).
        """
        if not item.is_partial:
            listed.count += 1
            listed.raw_rel = raw_rel
            return
        output = partial_owner(raw_rel)
        if output is not None:
            self.on_own_entry(_own_entry(output, OwnRole.FILE))

    def report_listed_output(self, listed: _ListedOutput) -> None:
        """Report the name under which a listing read to its end shows the existing output.

        Two entries that are one file are two names, one of them a hard link of the user's: a
        directory that ignores case or Unicode form cannot hold both. Then the given name, already
        reported, is the only own one.
        """
        if listed.count == 1:
            self.on_own_entry(_own_entry(listed.raw_rel, OwnRole.FILE))

    def is_excluded(self, os_path: str, raw_rel: str, *, is_dir: bool) -> bool:
        # The root's own path is the base of every rule and is never folded; only the part
        # below it is, so a folded candidate still lies under the base.
        below = raw_rel.casefold() if self.root.case_insensitive else raw_rel
        return self.parser.match(os.path.join(self.root.os_path, below), is_dir=is_dir)

    def descends_into(self, os_path: str, result: os.stat_result) -> bool:
        """Whether the walk enters the directory at *os_path*; a filesystem boundary is reported.

        A Windows reparse-point directory (a volume mounted into a folder, a junction) is
        never entered and is reported. A directory on a pseudo filesystem other than the root's
        own (``PSEUDO_FS_TYPES``, known from the mount table) is never entered and not reported:
        it holds no stored data, so there is nothing to include by giving it as its own root.
        With ``one_file_system`` any other directory on another device is reported and not
        entered.
        """
        if _is_reparse_point(result):
            self.on_boundary(os_path)
            return False
        if not self.pseudo_devices and not self.plan.one_file_system:
            return True
        device = self.device_of(os_path, result)
        if device == self.root_device:
            return True
        if device in self.pseudo_devices:
            return False
        if not self.plan.one_file_system:
            return True
        self.on_boundary(os_path)
        return False


def _ignore_boundary(_path: str) -> None:
    """Drop a reported boundary: the default of a walk called with the pinned signature."""


def _ignore_self_path(_skip_path: str, _spelled: str) -> None:
    """Drop a reported spelling of a skip path: the default of a walk called with the pinned signature."""


def _ignore_own_entry(_entry: OwnEntry) -> None:
    """Drop a reported own entry: the default of a walk called with the pinned signature."""


def make_walker(
    *,
    device_of: DeviceOf | None = None,
    list_directory: ListDirectory | None = None,
    mount_table: Callable[[], Iterable[str]] | None = None,
) -> ReportingWalkFiles:
    """Return a walker whose notion of a filesystem boundary comes from *device_of*.

    Args:
        device_of: Returns the device of the entry at a path from its stat result; the
            default is ``stat_result.st_dev``. A test passes its own to place a boundary
            inside a temporary directory.
        list_directory: Lists the entries of one directory, given its path and the
            ``(st_dev, st_ino)`` it must still have; the default streams :func:`os.scandir`
            and raises :class:`DirectoryChangedError` when the identity differs. A test passes
            its own to fail part-way through a listing, which a real filesystem does not do on
            demand.
        mount_table: Returns the lines of the Linux mount table, from which the walk learns
            the devices of pseudo filesystems; the default reads ``/proc/self/mountinfo`` on
            Linux and returns nothing elsewhere. A test passes its own to place a pseudo mount
            inside a temporary directory.

    Returns:
        A function satisfying the ``WalkFiles`` port that also takes every report keyword.

    Example:
        >>> make_walker(device_of=lambda path, result: 0) is not None
        True
    """
    sources = _Sources(
        device_of=device_of if device_of is not None else _st_dev,
        list_directory=list_directory if list_directory is not None else _scandir,
        mount_table=mount_table if mount_table is not None else read_mount_table,
    )

    def walk(
        root: RootInfo,
        *,
        plan: WalkPlan,
        on_boundary: Callable[[str], None] = _ignore_boundary,
        on_self_path: Callable[[str, str], None] = _ignore_self_path,
        on_own_entry: Callable[[OwnEntry], None] = _ignore_own_entry,
    ) -> Iterator[WalkedEntry]:
        """Yield a :class:`WalkedEntry` for the root and every entry below it the plan keeps.

        A directory's row comes after the rows of its own entries, except the subdirectories
        it descends into: those are listed later the same way, so their rows and everything
        below them come after it. So the root's row (followed if it is a symlink) comes after
        the entries directly below it that are not descended into, and before everything
        else. Errors never stop the walk: a
        directory that cannot be listed, or whose listing fails part-way, is a row with
        ``error`` set that keeps the entries read before the error; an entry whose stat fails
        is an ``OTHER`` row carrying only its path and error.

        Args:
            root: The root to walk.
            plan: Excludes, keys to skip and whether to stay on the root's filesystem.
            on_boundary: Called with the path of each directory recorded but not descended
                into because it lies on another filesystem than the root or is a Windows
                reparse point; by default nothing is reported.
            on_self_path: Called with a skip path and the path this walk spells it as, once for
                every listing of the directory that holds it (by identity), before that
                directory's entries; the file itself need not exist yet. By default nothing is
                reported.
            on_own_entry: Called with the output's folder as this walk names it and with the
                output in it, once for every directory row that is that folder (by identity),
                entered or not; the output need not exist yet. Called again after a listing that
                shows the output under another name than the one given. By default nothing is
                reported.

        Returns:
            A generator of entries: the real path as the operating system spells it, the record
            and the ``st_dev`` the walk read for it (None for an entry whose stat failed);
            nothing is read before the first item is requested.
        """
        reports = _Reports(on_boundary=on_boundary, on_self_path=on_self_path, on_own_entry=on_own_entry)
        return _walk_root(root, plan=plan, sources=sources, reports=reports)

    return walk


def _walk_root(
    root: RootInfo,
    *,
    plan: WalkPlan,
    sources: _Sources,
    reports: _Reports,
) -> Iterator[WalkedEntry]:
    try:
        result = os.stat(root.os_path)
    except OSError as exc:
        yield WalkedEntry(os_path=root.os_path, record=_error_record(_ROOT_REL_PATH, "", exc), device=None)
        return
    walk = _Walk(
        root=root,
        plan=plan,
        parser=_exclude_parser(root, plan),
        device_of=sources.device_of,
        list_directory=sources.list_directory,
        root_device=sources.device_of(root.os_path, result),
        pseudo_devices=devices_of_types(sources.mount_table(), PSEUDO_FS_TYPES),
        names=_NameCache(),
        on_boundary=reports.on_boundary,
        on_self_path=reports.on_self_path,
        on_own_entry=reports.on_own_entry,
        self_files=_self_files(plan.skip_paths, case_insensitive=root.case_insensitive),
    )
    record = _describe(walk, root.os_path, "", result)
    if record.kind is not EntryKind.DIR:
        yield WalkedEntry(os_path=root.os_path, record=record, device=result.st_dev)
        return
    walk.report_output_folder("", _identity(result))
    stack = [_Pending(root.os_path, "", record, _identity(result))]
    while stack:
        yield from _list_directory(walk, stack.pop(), stack)


def _list_directory(walk: _Walk, pending: _Pending, stack: list[_Pending]) -> Iterator[WalkedEntry]:
    """Yield *pending*'s entries, then its row; push its subdirectories onto *stack*.

    The row comes last because a generator cannot change a row it has already yielded, and an
    error can end the listing at any entry. Only the listing's own errors are caught here;
    ``_visit`` handles the errors of one entry.
    """
    error: str | None = None
    listed = _ListedOutput()
    _report_self_paths(walk, pending)
    with contextlib.closing(walk.list_directory(pending.os_path, pending.identity)) as entries:
        while True:
            try:
                entry = next(entries)
            except StopIteration:
                break
            except OSError as exc:
                error = type(exc).__name__
                break
            item = _visit(walk, entry, pending, stack=stack, listed=listed)
            if item is not None:
                yield item
    if error is None:
        walk.report_listed_output(listed)
    record = pending.record if error is None else replace(pending.record, error=error)
    yield WalkedEntry(os_path=pending.os_path, record=record, device=pending.identity[0])


def _report_self_paths(walk: _Walk, pending: _Pending) -> None:
    """Tell ``on_self_path`` how this walk spells each skip path whose directory *pending* is.

    The walk spells every path from the root down, so a skip path given through a symbolic link
    (or another mount of the same directory) has a second spelling inside the root; a ``diff``
    matches its own files by that text. The skip path's own last part is kept, so the case the
    caller gave survives on a case-insensitive root.
    """
    for item in walk.self_files:
        if item.directory == pending.identity:
            walk.on_self_path(item.path, os.path.join(pending.os_path, item.spelling))


def _scandir(path: str, identity: tuple[int, int]) -> Generator[os.DirEntry[str]]:
    """Stream the entries of the directory at *path* if it still has *identity*.

    On POSIX the directory is opened once and both the identity check and the listing go
    through that descriptor, so a swap at the path after the check cannot redirect the
    listing. Windows cannot list through a descriptor; there the path is checked just before
    it is listed, which leaves only the moment between the two.

    Raises:
        DirectoryChangedError: The path names another directory than the one described.
    """
    if os.scandir not in os.supports_fd:
        _require_identity(path, os.stat(path), identity)
        with os.scandir(path) as entries:
            yield from entries
        return
    descriptor = os.open(path, os.O_RDONLY | _O_DIRECTORY | _O_CLOEXEC)
    try:
        _require_identity(path, os.fstat(descriptor), identity)
        with os.scandir(descriptor) as entries:
            yield from entries
    finally:
        os.close(descriptor)


def _require_identity(path: str, result: os.stat_result, identity: tuple[int, int]) -> None:
    if _identity(result) != identity:
        raise DirectoryChangedError(errno.ESTALE, "directory changed while walking", path)


def _identity(result: os.stat_result) -> tuple[int, int]:
    return (result.st_dev, result.st_ino)


def _visit(
    walk: _Walk, entry: os.DirEntry[str], parent: _Pending, *, stack: list[_Pending], listed: _ListedOutput
) -> WalkedEntry | None:
    """The item of one entry, or None when it is left out or waits on *stack* as a directory.

    The entry's path is built from its parent's, because a listing through a descriptor
    gives entries whose ``path`` is only their name.
    """
    os_path = os.path.join(parent.os_path, entry.name)
    raw_rel = _raw_below(parent.raw_rel, entry.name)
    own_file = walk.self_file_at(os_path) if walk.self_files else None
    if own_file is not None:
        walk.note_self_file(own_file, raw_rel, listed)
        return None
    if walk.is_excluded(os_path, raw_rel, is_dir=_entry_is_dir(entry)):
        return None
    try:
        result = _lstat(entry, os_path)
    except OSError as exc:
        return WalkedEntry(os_path=os_path, record=_error_record(safe_text(raw_rel), raw_rel, exc), device=None)
    record = _describe(walk, os_path, raw_rel, result)
    if record.kind is EntryKind.DIR:
        walk.report_output_folder(raw_rel, _identity(result))
        if walk.descends_into(os_path, result):
            stack.append(_Pending(os_path, raw_rel, record, _identity(result)))
            return None
    return WalkedEntry(os_path=os_path, record=record, device=result.st_dev)


def _directory_identity(path: str) -> tuple[int, int] | None:
    """``(st_dev, st_ino)`` of the directory at *path* with symlinks followed; None when unreadable."""
    try:
        result = os.stat(path)
    except OSError:
        return None
    return (result.st_dev, result.st_ino)


def _names_the_own_file(item: _SelfFile, listed: str, os_path: str) -> bool:
    """Whether the entry *listed* at *os_path*, in *item*'s directory, is *item*'s file itself.

    The name the caller gave is the own file by definition. A name that matches only after
    case folding or Unicode normalisation is the own file only when the entry and the skip path
    name one file (same device and inode, links not followed): on a filesystem that ignores case
    or Unicode form they do, elsewhere the entry is a user's file. Both are read at this moment,
    because the own file may not exist yet, or may be replaced during the run; when either
    cannot be read, the entry is not the own file and is recorded.
    """
    if listed == item.spelling:
        return True
    own = _entry_identity(item.path)
    return own is not None and own == _entry_identity(os_path)


def _entry_identity(path: str) -> tuple[int, int] | None:
    """``(st_dev, st_ino)`` of the entry at *path* itself, a link not followed; None when unreadable."""
    try:
        result = os.lstat(path)
    except OSError:
        return None
    return _identity(result)


def _self_files(paths: tuple[str, ...], *, case_insensitive: bool) -> tuple[_SelfFile, ...]:
    """The skip paths whose directory exists, each as its name and its directory's identity.

    A name shaped like a partial file's is one only when the output it would become is a skip path
    too: the user may give the output itself such a name.
    """
    names = {os.path.basename(path) for path in paths}
    files: list[_SelfFile] = []
    for path in paths:
        parent, name = os.path.split(path)
        directory = _directory_identity(parent)
        if directory is not None:
            folded = own_name_key(name, case_insensitive=case_insensitive)
            is_partial = partial_owner(name) in names
            files.append(_SelfFile(name=folded, directory=directory, path=path, spelling=name, is_partial=is_partial))
    return tuple(files)


def _exclude_parser(root: RootInfo, plan: WalkPlan) -> IgnoreParser:
    rules: list[str] = list(DEFAULT_EXCLUDE_PATTERNS)
    if root.os_path == "/":
        rules.extend(PSEUDO_FS_PATTERNS)
    rules.extend(plan.excludes)
    # igittigitt's default folds case on macOS and Windows; the root's setting decides instead,
    # through the casefold below, so a case-sensitive root compares case on every OS.
    parser = IgnoreParser(fold_case=False)
    for rule in rules:
        parser.add_rule(rule.casefold() if root.case_insensitive else rule, base_path=root.os_path)
    return parser


def _describe(walk: _Walk, os_path: str, raw_rel: str, result: os.stat_result) -> FileRecord:
    kind = _kind(result.st_mode)
    rel_path = safe_text(raw_rel) if raw_rel else _ROOT_REL_PATH
    ownership = _ownership(result, walk.names)
    win = _win_fields(result)
    acl = _acl(os_path, kind, walk.root)
    return FileRecord(
        rel_path=rel_path,
        kind=kind,
        size=result.st_size if kind is EntryKind.FILE else None,
        mode=ownership.mode,
        uid=ownership.uid,
        gid=ownership.gid,
        owner=ownership.owner,
        group=ownership.group,
        win_attributes=win.win_attributes,
        reparse_tag=win.reparse_tag,
        link_target=_link_target(os_path) if kind is EntryKind.SYMLINK else None,
        file_id=str(result.st_ino),
        name_key=_name_key(raw_rel, rel_path),
        nlink=result.st_nlink,
        mtime_ns=result.st_mtime_ns,
        ctime_ns=ownership.ctime_ns,
        atime_ns=result.st_atime_ns,
        birth_ns=_birth_ns(result) if Capability.BIRTH_TIME in walk.root.capabilities else None,
        acl_hash=acl.hash,
        acl_text=acl.text,
    )


def _error_record(rel_path: str, raw_rel: str, exc: OSError) -> FileRecord:
    return FileRecord(
        rel_path=rel_path,
        kind=EntryKind.OTHER,
        name_key=_name_key(raw_rel, rel_path),
        error=type(exc).__name__,
    )


def _kind(mode: int) -> EntryKind:
    if stat.S_ISREG(mode):
        return EntryKind.FILE
    if stat.S_ISDIR(mode):
        return EntryKind.DIR
    if stat.S_ISLNK(mode):
        return EntryKind.SYMLINK
    return EntryKind.OTHER


def _raw_below(parent: str, name: str) -> str:
    """The raw path of *name* in the directory *parent*, both relative to the root (``""`` is the root)."""
    return f"{parent}/{name}" if parent else name


def _own_entry(raw_rel: str, role: OwnRole) -> OwnEntry:
    """The own entry of the raw path *raw_rel*, named as the row of that path would be."""
    rel_path = safe_text(raw_rel) or _ROOT_REL_PATH
    return OwnEntry(rel_path=rel_path, name_key=_name_key(raw_rel, rel_path), role=role)


def _name_key(raw_rel: str, rel_path: str) -> str | None:
    """The hex of the raw names below the root when escaping changed them, else None."""
    if not raw_rel or raw_rel == rel_path:
        return None
    return os.fsencode(raw_rel).hex()


def _entry_is_dir(entry: os.DirEntry[str]) -> bool:
    try:
        return entry.is_dir(follow_symlinks=False)
    except OSError:
        return False


def _lstat(entry: os.DirEntry[str], os_path: str) -> os.stat_result:
    # On Windows a DirEntry's stat leaves st_ino, st_nlink and st_dev at 0.
    if sys.platform == "win32":
        return os.lstat(os_path)
    return entry.stat(follow_symlinks=False)


def _st_dev(_path: str, result: os.stat_result) -> int:
    return result.st_dev


def _is_reparse_point(result: os.stat_result) -> bool:
    if sys.platform == "win32":
        return bool(result.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT)
    return False


def _ownership(result: os.stat_result, names: _NameCache) -> _Ownership:
    if sys.platform == "win32":
        return _Ownership()
    return _Ownership(
        mode=result.st_mode,
        uid=result.st_uid,
        gid=result.st_gid,
        owner=names.user(result.st_uid),
        group=names.group(result.st_gid),
        ctime_ns=result.st_ctime_ns,
    )


def _win_fields(result: os.stat_result) -> _WinFields:
    if sys.platform == "win32":
        return _WinFields(win_attributes=result.st_file_attributes, reparse_tag=result.st_reparse_tag)
    return _WinFields()


def _birth_ns(result: os.stat_result) -> int | None:
    value: object = getattr(result, "st_birthtime_ns", None)
    return value if isinstance(value, int) else None


def _link_target(os_path: str) -> str | None:
    try:
        return safe_text(os.readlink(os_path))
    except OSError:
        return None


def _acl(os_path: str, kind: EntryKind, root: RootInfo) -> _Acl:
    if Capability.ACL not in root.capabilities or kind not in {EntryKind.FILE, EntryKind.DIR}:
        return _Acl()
    raw = _read_acl_xattr(os_path)
    if raw is None:
        return _Acl()
    return _Acl(hash=hashlib.sha256(raw).hexdigest(), text=format_posix_acl(raw))


def _read_acl_xattr(os_path: str) -> bytes | None:
    if sys.platform != "linux":
        return None
    try:
        return os.getxattr(os_path, POSIX_ACL_XATTR, follow_symlinks=False)
    except OSError:
        return None


def _user_name(uid: int) -> str | None:
    if sys.platform == "win32":
        return None
    try:
        return pwd.getpwuid(uid).pw_name
    except KeyError:
        return None


def _group_name(gid: int) -> str | None:
    if sys.platform == "win32":
        return None
    try:
        return grp.getgrgid(gid).gr_name
    except KeyError:
        return None


#: The walker every production caller uses: devices come from ``st_dev``.
walk_files: ReportingWalkFiles = make_walker()


__all__ = [
    "POSIX_ACL_XATTR",
    "DirectoryChangedError",
    "make_walker",
    "walk_files",
]
