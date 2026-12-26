r"""Process Monitor events: what they are, and what each one changes.

A reader turns a log into :class:`LogEvent` objects, whatever the format of the log. The rules here say what
such an event did to its file, key or value; they know nothing of the log's format or of a diff.

The numbers and names of the operations follow procmon-parser 0.4.0 (``procmon_parser/consts.py``), MIT
license, Copyright (c) [2020] [Ely Ronnen].

Example:
    >>> event = LogEvent(
    ...     process=0, operation="WriteFile", path="C:\\work\\a.txt", result="SUCCESS",
    ...     detail=EventDetail(), time="2026-01-01T00:00:00Z", time_ns=None,
    ... )
    >>> [effect.value for effect in effects_of(event, by_system=False)]
    ['write']
"""

from __future__ import annotations

from dataclasses import dataclass
from hashlib import blake2b
from types import MappingProxyType
from typing import TYPE_CHECKING, Final, NamedTuple, Protocol, Self

from .classify import ALWAYS_METADATA_FIELDS, CAPABILITY_FIELDS, NAME_FIELD
from .enums import ChangeEffect, DiffCategory, Explained

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping

    from .procmon_paths import ChangeRow

_IDENTITY_BYTES: Final = 16

#: The process id of ``System``, the process Windows itself writes and flushes from.
SYSTEM_PID: Final = 4
_SYSTEM_NAME: Final = "System"

SUCCESS: Final = "SUCCESS"
_WRITERS_RESULT: Final = "FILE LOCKED WITH WRITERS"
#: Results other than success with which an event still did what it was asked for.
_PASSED_RESULTS: Final = frozenset(
    {
        SUCCESS,
        "BUFFER OVERFLOW",
        "NO MORE ENTRIES",
        "NO MORE FILES",
        "END OF FILE",
        "REPARSE",
        "FAST IO DISALLOWED",
        _WRITERS_RESULT,
        "FILE LOCKED WITH ONLY READERS",
        "NOTIFY ENUM DIR",
    }
)

#: The registry operations by their number in a PML log.
REGISTRY_OPERATIONS: Final[Mapping[int, str]] = MappingProxyType(
    dict(
        enumerate(
            (
                "RegOpenKey",
                "RegCreateKey",
                "RegCloseKey",
                "RegQueryKey",
                "RegSetValue",
                "RegQueryValue",
                "RegEnumValue",
                "RegEnumKey",
                "RegSetInfoKey",
                "RegDeleteKey",
                "RegDeleteValue",
                "RegFlushKey",
                "RegLoadKey",
                "RegUnloadKey",
                "RegRenameKey",
                "RegQueryMultipleValueKey",
                "RegSetKeySecurity",
                "RegQueryKeySecurity",
            )
        )
    )
)

#: The file operations by their number in a PML log.
FILE_OPERATIONS: Final[Mapping[int, str]] = MappingProxyType(
    dict(
        enumerate(
            (
                "VolumeDismount",
                "VolumeMount",
                "FASTIO_MDL_WRITE_COMPLETE",
                "WriteFile2",
                "FASTIO_MDL_READ_COMPLETE",
                "ReadFile2",
                "QueryOpen",
                "FASTIO_CHECK_IF_POSSIBLE",
                "IRP_MJ_12",
                "IRP_MJ_11",
                "IRP_MJ_10",
                "IRP_MJ_9",
                "IRP_MJ_8",
                "FASTIO_NOTIFY_STREAM_FO_CREATION",
                "FASTIO_RELEASE_FOR_CC_FLUSH",
                "FASTIO_ACQUIRE_FOR_CC_FLUSH",
                "FASTIO_RELEASE_FOR_MOD_WRITE",
                "FASTIO_ACQUIRE_FOR_MOD_WRITE",
                "FASTIO_RELEASE_FOR_SECTION_SYNCHRONIZATION",
                "CreateFileMapping",
                "CreateFile",
                "CreatePipe",
                "IRP_MJ_CLOSE",
                "ReadFile",
                "WriteFile",
                "QueryInformationFile",
                "SetInformationFile",
                "QueryEAFile",
                "SetEAFile",
                "FlushBuffersFile",
                "QueryVolumeInformation",
                "SetVolumeInformation",
                "DirectoryControl",
                "FileSystemControl",
                "DeviceIoControl",
                "InternalDeviceIoControl",
                "Shutdown",
                "LockUnlockFile",
                "CloseFile",
                "CreateMailSlot",
                "QuerySecurityFile",
                "SetSecurityFile",
                "Power",
                "SystemControl",
                "DeviceChange",
                "QueryFileQuota",
                "SetFileQuota",
                "PlugAndPlay",
            )
        )
    )
)

#: The names of the file operations that have sub-operations: first by the operation's number, then by the
#: sub-operation's.
FILE_SUB_OPERATIONS: Final[Mapping[int, Mapping[int, str]]] = MappingProxyType(
    {
        # QueryInformationFile
        25: MappingProxyType(
            {
                4: "QueryBasicInformationFile",
                5: "QueryStandardInformationFile",
                6: "QueryFileInternalInformationFile",
                7: "QueryEaInformationFile",
                9: "QueryNameInformationFile",
                14: "QueryPositionInformationFile",
                18: "QueryAllInformationFile",
                20: "QueryEndOfFile",
                22: "QueryStreamInformationFile",
                28: "QueryCompressionInformationFile",
                29: "QueryId",
                31: "QueryMoveClusterInformationFile",
                34: "QueryNetworkOpenInformationFile",
                35: "QueryAttributeTagFile",
                37: "QueryIdBothDirectory",
                39: "QueryValidDataLength",
                40: "QueryShortNameInformationFile",
                43: "QueryIoPiorityHint",
                46: "QueryLinks",
                48: "QueryNormalizedNameInformationFile",
                49: "QueryNetworkPhysicalNameInformationFile",
                50: "QueryIdGlobalTxDirectoryInformation",
                51: "QueryIsRemoteDeviceInformation",
                52: "QueryAttributeCacheInformation",
                53: "QueryNumaNodeInformation",
                54: "QueryStandardLinkInformation",
                55: "QueryRemoteProtocolInformation",
                56: "QueryRenameInformationBypassAccessCheck",
                57: "QueryLinkInformationBypassAccessCheck",
                58: "QueryVolumeNameInformation",
                59: "QueryIdInformation",
                60: "QueryIdExtdDirectoryInformation",
                62: "QueryHardLinkFullIdInformation",
                63: "QueryIdExtdBothDirectoryInformation",
                67: "QueryDesiredStorageClassInformation",
                68: "QueryStatInformation",
                69: "QueryMemoryPartitionInformation",
                70: "QuerySatLxInformation",
                71: "QueryCaseSensitiveInformation",
                72: "QueryLinkInformationEx",
                73: "QueryLinkInfomraitonBypassAccessCheck",
                74: "QueryStorageReservedIdInformation",
                75: "QueryCaseSensitiveInformationForceAccessCheck",
            }
        ),
        # SetInformationFile
        26: MappingProxyType(
            {
                4: "SetBasicInformationFile",
                10: "SetRenameInformationFile",
                11: "SetLinkInformationFile",
                13: "SetDispositionInformationFile",
                14: "SetPositionInformationFile",
                19: "SetAllocationInformationFile",
                20: "SetEndOfFileInformationFile",
                22: "SetFileStreamInformation",
                23: "SetPipeInformation",
                39: "SetValidDataLengthInformationFile",
                40: "SetShortNameInformation",
                61: "SetReplaceCompletionInformation",
                64: "SetDispositionInformationEx",
                65: "SetRenameInformationEx",
                66: "SetRenameInformationExBypassAccessCheck",
                74: "SetStorageReservedIdInformation",
            }
        ),
        # QueryVolumeInformation
        30: MappingProxyType(
            {
                1: "QueryInformationVolume",
                2: "QueryLabelInformationVolume",
                3: "QuerySizeInformationVolume",
                4: "QueryDeviceInformationVolume",
                5: "QueryAttributeInformationVolume",
                6: "QueryControlInformationVolume",
                7: "QueryFullSizeInformationVolume",
                8: "QueryObjectIdInformationVolume",
            }
        ),
        # SetVolumeInformation
        31: MappingProxyType(
            {
                1: "SetControlInformationVolume",
                2: "SetLabelInformationVolume",
                8: "SetObjectIdInformationVolume",
            }
        ),
        # DirectoryControl
        32: MappingProxyType(
            {
                1: "QueryDirectory",
                2: "NotifyChangeDirectory",
            }
        ),
        # LockUnlockFile
        37: MappingProxyType(
            {
                1: "LockFile",
                2: "UnlockFileSingle",
                3: "UnlockFileAll",
                4: "UnlockFileByKey",
            }
        ),
        # PlugAndPlay
        47: MappingProxyType(
            {
                0: "StartDevice",
                1: "QueryRemoveDevice",
                2: "RemoveDevice",
                3: "CancelRemoveDevice",
                4: "StopDevice",
                5: "QueryStopDevice",
                6: "CancelStopDevice",
                7: "QueryDeviceRelations",
                8: "QueryInterface",
                9: "QueryCapabilities",
                10: "QueryResources",
                11: "QueryResourceRequirements",
                12: "QueryDeviceText",
                13: "FilterResourceRequirements",
                15: "ReadConfig",
                16: "WriteConfig",
                17: "Eject",
                18: "SetLock",
                19: "QueryId2",
                20: "QueryPnpDeviceState",
                21: "QueryBusInformation",
                22: "DeviceUsageNotification",
                23: "SurpriseRemoval",
                24: "QueryLegacyBusInformation",
            }
        ),
    }
)

_NETWORK_NAMES: Final = (
    "Unknown",
    "Other",
    "Send",
    "Receive",
    "Accept",
    "Connect",
    "Disconnect",
    "Reconnect",
    "Retransmit",
    "TCPCopy",
)
#: Operations of the events that concern no file and no registry key.
_OTHER_OPERATIONS: Final = frozenset(
    {
        "Process Defined",
        "Process Create",
        "Process Exit",
        "Thread Create",
        "Thread Exit",
        "Load Image",
        "Thread Profile",
        "Process Start",
        "Process Statistics",
        "System Statistics",
        "Thread Profiling",
        "Process Profiling",
        "Debug Output Profiling",
        *(f"{protocol} {name}" for protocol in ("TCP", "UDP") for name in _NETWORK_NAMES),
    }
)
_KNOWN_OPERATIONS: Final = frozenset(
    {
        *REGISTRY_OPERATIONS.values(),
        *FILE_OPERATIONS.values(),
        *(name for names in FILE_SUB_OPERATIONS.values() for name in names.values()),
        *_OTHER_OPERATIONS,
    }
)

#: Names only a log saved with Advanced Output holds. ``IRP_MJ_CLOSE`` is not one of them: a normal log has it too.
_ADVANCED_OPERATIONS: Final = frozenset({"IRP_MJ_CREATE", "IRP_MJ_WRITE", "IRP_MJ_SET_INFORMATION"})

#: The file system controls that change a file, by their code in the Windows SDK (``winioctl.h``).
_CONTROL_NAMES: Final[Mapping[int, str]] = MappingProxyType(
    {
        0x900A4: "FSCTL_SET_REPARSE_POINT",
        0x900AC: "FSCTL_DELETE_REPARSE_POINT",
        0x900C4: "FSCTL_SET_SPARSE",
        0x900D7: "FSCTL_SET_ENCRYPTION",
        0x900DF: "FSCTL_WRITE_RAW_ENCRYPTED",
        0x980C8: "FSCTL_SET_ZERO_DATA",
        0x98268: "FSCTL_OFFLOAD_WRITE",
        0x98344: "FSCTL_DUPLICATE_EXTENTS_TO_FILE",
        0x9C040: "FSCTL_SET_COMPRESSION",
    }
)


@dataclass(frozen=True, slots=True, kw_only=True)
class LogProcess:
    """One process of a log.

    Attributes:
        name: The name of its program file.
        pid: Its process id; None when the log does not hold it.
        parent_pid: The process id of the process that started it.
        image_path: The path of its program file.
        user: The account it ran as.
        command_line: Its command line.
        started: When it started, as ISO UTC text.

    Example:
        >>> LogProcess(name="app.exe", pid=100).command_line
        ''
    """

    name: str
    pid: int | None
    parent_pid: int | None = None
    image_path: str = ""
    user: str = ""
    command_line: str = ""
    started: str = ""


class ProcessSeen(NamedTuple):
    """A process and the number the events of its log name it by.

    Attributes:
        number: The number, unique within the log.
        process: The process.

    Example:
        >>> ProcessSeen(3, LogProcess(name="app.exe", pid=100)).number
        3
    """

    number: int
    process: LogProcess


@dataclass(frozen=True, slots=True, kw_only=True)
class EventDetail:
    """The details of an event that decide what it changed; what the log does not say is None or False.

    Attributes:
        open_result: How ``CreateFile`` ended, for example ``Created`` or ``Opened``.
        delete_on_close: Whether the file goes when the handle is closed.
        delete: Whether a disposition marks the file for deletion or takes that back.
        new_path: The new name a rename or a link gives.
        page_protection: The protection of a file mapping, for example ``PAGE_READWRITE``.
        control: The name of a file system control, as :func:`control_name` writes it.
        key_created: Whether ``RegCreateKey`` made the key rather than opened it.
        paging: Whether the memory manager wrote the data (Paging I/O or Synchronous Paging I/O).

    Example:
        >>> EventDetail(open_result="Opened").delete_on_close
        False
    """

    open_result: str | None = None
    delete_on_close: bool = False
    delete: bool | None = None
    new_path: str | None = None
    page_protection: str | None = None
    control: str | None = None
    key_created: bool = False
    paging: bool = False


@dataclass(frozen=True, slots=True, kw_only=True)
class LogEvent:
    """One file or registry event of a log.

    Attributes:
        process: The number of the process within its log.
        operation: Process Monitor's name of the operation, for example ``WriteFile``.
        path: The path as the log holds it.
        result: Process Monitor's text of the result, for example ``SUCCESS``.
        detail: The details that decide what the event changed.
        time: ISO UTC text from a PML log, the text of the column from a CSV log.
        time_ns: Nanoseconds since 1970; None for a CSV log.

    Example:
        >>> LogEvent(
        ...     process=0, operation="ReadFile", path="C:\\\\work\\\\a.txt", result="SUCCESS",
        ...     detail=EventDetail(), time="", time_ns=None,
        ... ).operation
        'ReadFile'
    """

    process: int
    operation: str
    path: str
    result: str
    detail: EventDetail
    time: str
    time_ns: int | None


_TRUNCATIONS: Final = frozenset(
    {"SetEndOfFileInformationFile", "SetAllocationInformationFile", "SetValidDataLengthInformationFile"}
)

#: Operations whose effect does not depend on their details.
_EFFECTS: Final[Mapping[str, ChangeEffect]] = MappingProxyType(
    {
        "WriteFile": ChangeEffect.WRITE,
        **dict.fromkeys(_TRUNCATIONS, ChangeEffect.WRITE),
        "SetBasicInformationFile": ChangeEffect.METADATA,
        "SetEAFile": ChangeEffect.METADATA,
        "SetShortNameInformation": ChangeEffect.METADATA,
        "SetSecurityFile": ChangeEffect.SECURITY,
        "RegSetKeySecurity": ChangeEffect.SECURITY,
        "RegSetValue": ChangeEffect.WRITE,
        "RegDeleteValue": ChangeEffect.DELETE,
        "RegDeleteKey": ChangeEffect.DELETE,
        "RegSetInfoKey": ChangeEffect.METADATA,
        "RegLoadKey": ChangeEffect.HIVE,
        "RegUnloadKey": ChangeEffect.HIVE,
    }
)
_OPEN_EFFECTS: Final[Mapping[str | None, ChangeEffect]] = MappingProxyType(
    {
        "Created": ChangeEffect.CREATE,
        "Superseded": ChangeEffect.CREATE,
        "Overwritten": ChangeEffect.WRITE,
    }
)
_CONTROL_EFFECTS: Final[Mapping[str | None, ChangeEffect]] = MappingProxyType(
    {
        "FSCTL_SET_REPARSE_POINT": ChangeEffect.METADATA,
        "FSCTL_DELETE_REPARSE_POINT": ChangeEffect.METADATA,
        "FSCTL_SET_COMPRESSION": ChangeEffect.METADATA,
        "FSCTL_SET_ENCRYPTION": ChangeEffect.METADATA,
        "FSCTL_SET_SPARSE": ChangeEffect.METADATA,
        "FSCTL_SET_ZERO_DATA": ChangeEffect.WRITE,
        "FSCTL_OFFLOAD_WRITE": ChangeEffect.WRITE,
        "FSCTL_DUPLICATE_EXTENTS_TO_FILE": ChangeEffect.WRITE,
        "FSCTL_WRITE_RAW_ENCRYPTED": ChangeEffect.WRITE,
    }
)


#: The operation that opens or makes a file. The deletion it brings, Delete On Close, outlasts a mark set to off.
OPENING: Final = "CreateFile"


def _opened(detail: EventDetail) -> tuple[ChangeEffect, ...]:
    effect = _OPEN_EFFECTS.get(detail.open_result)
    deleted = (ChangeEffect.DELETE,) if detail.delete_on_close else ()
    return deleted if effect is None else (effect, *deleted)


def _marked(detail: EventDetail) -> tuple[ChangeEffect, ...]:
    return (ChangeEffect.DELETE,) if detail.delete else ()


def _renamed(detail: EventDetail) -> tuple[ChangeEffect, ...]:
    return (ChangeEffect.RENAME,) if detail.new_path else ()


def _linked(detail: EventDetail) -> tuple[ChangeEffect, ...]:
    return (ChangeEffect.LINK,) if detail.new_path else ()


def _controlled(detail: EventDetail) -> tuple[ChangeEffect, ...]:
    effect = _CONTROL_EFFECTS.get(detail.control)
    return () if effect is None else (effect,)


def _key_opened(detail: EventDetail) -> tuple[ChangeEffect, ...]:
    return (ChangeEffect.CREATE,) if detail.key_created else ()


#: Operations whose effect their details decide.
_DETAIL_RULES: Final[Mapping[str, Callable[[EventDetail], tuple[ChangeEffect, ...]]]] = MappingProxyType(
    {
        OPENING: _opened,
        "SetDispositionInformationFile": _marked,
        "SetDispositionInformationEx": _marked,
        "SetRenameInformationFile": _renamed,
        "SetRenameInformationEx": _renamed,
        "SetRenameInformationExBypassAccessCheck": _renamed,
        "RegRenameKey": _renamed,
        "SetLinkInformationFile": _linked,
        "FileSystemControl": _controlled,
        "RegCreateKey": _key_opened,
    }
)


def process_identity(process: LogProcess) -> bytes:
    r"""Return what tells *process* from every other one of a recording, also across its files.

    Windows gives a process id again once its process has ended, so the start time belongs to it. A log
    without start times, a CSV, leaves the texts: two processes that agree in all of them count as one.

    Args:
        process: A process of a log.

    Returns:
        A digest of fixed size, because a command line can be long and every process is remembered.

    Example:
        >>> first = LogProcess(name="app.exe", pid=100, started="2026-01-01T00:00:00Z")
        >>> later = LogProcess(name="app.exe", pid=100, started="2026-01-01T00:05:00Z")
        >>> process_identity(first) == process_identity(later)
        False
    """
    texts = (process.image_path, process.started)
    if not process.started:
        texts = (process.image_path, process.user, process.command_line)
    # repr keeps neighbouring texts apart whatever characters they hold.
    return blake2b(repr((process.name, process.pid, texts)).encode(), digest_size=_IDENTITY_BYTES).digest()


def is_system(process: LogProcess) -> bool:
    """Tell whether *process* is ``System``, which writes for other programs.

    Args:
        process: A process of the log.

    Returns:
        Whether its process id is 4; for a log without process ids, whether its name is ``System``.

    Example:
        >>> is_system(LogProcess(name="System", pid=None)), is_system(LogProcess(name="System", pid=999))
        (True, False)
    """
    return process.name == _SYSTEM_NAME if process.pid is None else process.pid == SYSTEM_PID


def _is_write_back(event: LogEvent) -> bool:
    """Tell whether *event*, done by System, only brings a program's earlier write to the disk.

    A write that came over a network share is System's too, but no paging write. The operations that
    set a size carry no such flag.
    """
    return event.operation in _TRUNCATIONS or (event.operation == "WriteFile" and event.detail.paging)


def _mapped(event: LogEvent) -> tuple[ChangeEffect, ...]:
    """Judge a file mapping: a write through it leaves no event of the program that wrote."""
    writable = "READWRITE" in (event.detail.page_protection or "")
    return (ChangeEffect.POSSIBLE,) if writable and event.result in {SUCCESS, _WRITERS_RESULT} else ()


def effects_of(event: LogEvent, *, by_system: bool) -> tuple[ChangeEffect, ...]:
    r"""Return what *event* changed.

    Args:
        event: An event of a log.
        by_system: Whether :func:`is_system` holds for its process.

    Returns:
        The effects in the order they happened; empty for an event that failed or changed nothing.

    Example:
        >>> event = LogEvent(
        ...     process=0, operation="CreateFile", path="C:\\work\\a.tmp", result="SUCCESS",
        ...     detail=EventDetail(open_result="Created", delete_on_close=True), time="", time_ns=None,
        ... )
        >>> [effect.value for effect in effects_of(event, by_system=False)]
        ['create', 'delete']
    """
    if event.operation == "CreateFileMapping":
        return _mapped(event)
    if event.result != SUCCESS:
        return ()
    if by_system and _is_write_back(event):
        return (ChangeEffect.WRITE_BACK,)
    rule = _DETAIL_RULES.get(event.operation)
    if rule is not None:
        return rule(event.detail)
    effect = _EFFECTS.get(event.operation)
    return () if effect is None else (effect,)


def takes_back_deletion(event: LogEvent) -> bool:
    r"""Tell whether *event* takes back a mark that would delete its file.

    A mark takes effect when the file is closed, and until then a program can take it back. An event that says so
    changes nothing by itself: a file without a mark stays as it is, and one opened with Delete On Close (a deletion
    by :data:`OPENING`) goes all the same.

    Args:
        event: An event of a log.

    Returns:
        Whether it succeeded and sets the mark of the file to off.

    Example:
        >>> event = LogEvent(
        ...     process=0, operation="SetDispositionInformationFile", path="C:\\work\\a.tmp", result="SUCCESS",
        ...     detail=EventDetail(delete=False), time="", time_ns=None,
        ... )
        >>> takes_back_deletion(event), effects_of(event, by_system=False)
        (True, ())
    """
    # Not handled: SetDispositionInformationEx with FILE_DISPOSITION_ON_CLOSE and without FILE_DISPOSITION_DELETE is
    # the one call that takes Delete On Close back. Such a file still counts as deleted.
    return event.result == SUCCESS and event.detail.delete is False


_INTO_STREAM: Final[Mapping[ChangeEffect, ChangeEffect]] = MappingProxyType(
    {ChangeEffect.RENAME: ChangeEffect.WRITE, ChangeEffect.LINK: ChangeEffect.METADATA}
)
_STREAM_METADATA: Final = frozenset({ChangeEffect.CREATE, ChangeEffect.WRITE, ChangeEffect.DELETE, ChangeEffect.RENAME})


def stream_effects(effects: Iterable[ChangeEffect]) -> tuple[ChangeEffect, ...]:
    """Return what *effects* on a stream mean for the file that holds the stream.

    A stream that is made, written, renamed or deleted leaves the file and its content where they were.

    Args:
        effects: The effects :func:`effects_of` gave for an event on a stream.

    Returns:
        The effects on the file, each once.

    Example:
        >>> [effect.value for effect in stream_effects((ChangeEffect.CREATE, ChangeEffect.DELETE))]
        ['metadata']
    """
    return tuple(dict.fromkeys(ChangeEffect.METADATA if effect in _STREAM_METADATA else effect for effect in effects))


def into_stream_effects(effects: Iterable[ChangeEffect]) -> tuple[ChangeEffect, ...]:
    """Return what *effects* of an event mean for the file they name when the new name is a stream.

    The content of a renamed file goes into the stream and the file stays, empty, under its own name: this is how a
    running program deletes itself. A stream can have no link, so one in a log says nothing about names.

    Args:
        effects: The effects of the event on the file its path names.

    Returns:
        The effects on that file, each once; none of them gives a new name.

    Example:
        >>> [effect.value for effect in into_stream_effects((ChangeEffect.RENAME,))]
        ['write']
    """
    return tuple(dict.fromkeys(_INTO_STREAM.get(effect, effect) for effect in effects))


def passive_effect(event: LogEvent) -> ChangeEffect:
    r"""Return what an event that changed nothing was: a read or a failed attempt.

    Args:
        event: An event :func:`effects_of` gave no effect for.

    Returns:
        ``FAILED`` or ``READ``. A result that only says how much there was to read is no failure.

    Example:
        >>> event = LogEvent(
        ...     process=0, operation="ReadFile", path="C:\\work\\a.txt", result="END OF FILE",
        ...     detail=EventDetail(), time="", time_ns=None,
        ... )
        >>> passive_effect(event).value
        'read'
    """
    return ChangeEffect.READ if event.result in _PASSED_RESULTS else ChangeEffect.FAILED


def control_name(code: int) -> str:
    """Return the name of a file system control.

    Args:
        code: Its control code.

    Returns:
        The name of a control that changes a file, the code in hex for every other one.

    Example:
        >>> control_name(0x98344), control_name(0x900A8)
        ('FSCTL_DUPLICATE_EXTENTS_TO_FILE', '0x900a8')
    """
    return _CONTROL_NAMES.get(code, hex(code))


def is_known_operation(name: str) -> bool:
    """Tell whether Process Monitor has an operation called *name*.

    Example:
        >>> is_known_operation("TCP Send"), is_known_operation("Datei schreiben")
        (True, False)
    """
    return name in _KNOWN_OPERATIONS


def concerns_no_change(name: str) -> bool:
    """Tell whether an operation called *name* is of a class that touches neither files nor the registry.

    Example:
        >>> concerns_no_change("Thread Create"), concerns_no_change("ReadFile"), concerns_no_change("Other")
        (True, False, False)
    """
    return name in _OTHER_OPERATIONS


def is_advanced_output(name: str) -> bool:
    """Tell whether only a log saved with Advanced Output holds an operation called *name*.

    Example:
        >>> is_advanced_output("IRP_MJ_WRITE"), is_advanced_output("IRP_MJ_CLOSE")
        (True, False)
    """
    return name in _ADVANCED_OPERATIONS


_METADATA_FIELDS: Final = frozenset(
    {*ALWAYS_METADATA_FIELDS, NAME_FIELD, *(name for names in CAPABILITY_FIELDS.values() for name in names)}
)

#: What :func:`passive_effect` answers: the event changed nothing, so its program has no part in a change.
PASSIVE_EFFECTS: Final = frozenset({ChangeEffect.READ, ChangeEffect.FAILED})
#: Effects that change nothing for certain: they never explain a change alone.
_PROVE_NOTHING: Final = PASSIVE_EFFECTS | {ChangeEffect.WRITE_BACK, ChangeEffect.POSSIBLE}
_WRITING: Final = frozenset(
    {
        ChangeEffect.CREATE,
        ChangeEffect.WRITE,
        ChangeEffect.RENAME,
        ChangeEffect.LINK,
        ChangeEffect.DELETE,
        ChangeEffect.HIVE,
    }
)
_CONTENT_EFFECTS: Final = _WRITING - {ChangeEffect.DELETE}
_CONTENT_CATEGORIES: Final = frozenset({DiffCategory.MODIFIED, DiffCategory.SILENT})
_METADATA_CATEGORIES: Final = frozenset({DiffCategory.METADATA, DiffCategory.SELF})
_ANY_CHANGE: Final = frozenset(ChangeEffect) - _PROVE_NOTHING
#: The effects that explain a change, by its category.
_EXPLAINING: Final[Mapping[DiffCategory, frozenset[ChangeEffect]]] = MappingProxyType(
    {
        DiffCategory.ADDED: _CONTENT_EFFECTS,
        DiffCategory.DELETED: frozenset({ChangeEffect.DELETE, ChangeEffect.RENAME, ChangeEffect.HIVE}),
        DiffCategory.MODIFIED: _CONTENT_EFFECTS,
        DiffCategory.SILENT: _CONTENT_EFFECTS,
        # Setting a reparse point turns a folder into a link with no other event.
        DiffCategory.TYPE_CHANGED: _WRITING - {ChangeEffect.WRITE} | {ChangeEffect.METADATA},
        DiffCategory.METADATA: _ANY_CHANGE,
        DiffCategory.SELF: _ANY_CHANGE,
    }
)


class Deed(Protocol):
    """What :class:`Verdict` has to know of something that was done to a file, key or value.

    ``effect`` is what it did, ``earlier`` whether it was done to something that had the name before,
    ``via`` the move or key through which it reached the thing, None when it was done to the thing itself, and
    ``gave_name`` whether it is a LINK that gave the thing its name.
    """

    @property
    def effect(self) -> ChangeEffect: ...

    @property
    def earlier(self) -> bool: ...

    @property
    def via(self) -> str | None: ...

    @property
    def gave_name(self) -> bool: ...


def _judged_category(change: ChangeRow) -> DiffCategory:
    """Return the category *change* is judged as: METADATA when nothing but metadata differs."""
    # An added or deleted entry lists no field, and is no change of metadata.
    if change.changed and _METADATA_FIELDS.issuperset(change.changed):
        return DiffCategory.METADATA
    return change.category


@dataclass(frozen=True, slots=True, kw_only=True)
class Verdict:
    r"""What the deeds done to a changed thing say about the change.

    A LINK puts a file under a new name, so it explains what is there now. For the name the file had already it
    explains changed metadata, such as the number of names, and is listed beside any other change as no cause of it.

    Attributes:
        category: The category the change was judged as.
        writer: Whether a deed made or wrote the thing itself, under the name it has now. What only may have
            written it is left out then.
        explained: Whether the deeds explain the change.

    Example:
        >>> from .procmon_paths import ChangeRow
        >>> row = ChangeRow(
        ...     change_id=1, root="C:", path="C:\\work\\a.txt", value_name=None, category=DiffCategory.MODIFIED,
        ...     noise=False, volatile=False, changed=("size",), is_registry=False, old_path=None,
        ... )
        >>> Verdict.of([], row).explained.value
        'no'
    """

    category: DiffCategory
    writer: bool
    explained: Explained

    @classmethod
    def of(cls, deeds: Iterable[Deed], change: ChangeRow) -> Self:
        """Judge *change* by everything that was done to it; the deeds are read once and none is kept.

        Args:
            deeds: What was done to the thing that changed.
            change: The change of the diff.

        Returns:
            The verdict; ask :meth:`keeps` which of the deeds are causes.
        """
        category = _judged_category(change)
        writing = _WRITING | {ChangeEffect.CHILD} if category == DiffCategory.METADATA else _WRITING
        seen: set[ChangeEffect] = set()
        writer = False
        for deed in deeds:
            if category not in _METADATA_CATEGORIES and _only_added_a_name(deed):
                continue
            seen.add(deed.effect)
            writer = writer or (deed.effect in writing and not deed.earlier and deed.via is None)
        kept = {effect for effect in seen if _is_kept(effect, category, writer=writer)}
        return cls(category=category, writer=writer, explained=_explained(kept, category))

    def keeps(self, deed: Deed) -> bool:
        """Tell whether *deed*, one of those the verdict was made of, is listed as a cause of the change."""
        return _is_kept(deed.effect, self.category, writer=self.writer)


def _only_added_a_name(deed: Deed) -> bool:
    """Tell whether *deed* gave the file another name than the one that changed, and left its content as it was."""
    return deed.effect == ChangeEffect.LINK and not deed.gave_name


def _is_kept(effect: ChangeEffect, category: DiffCategory, *, writer: bool) -> bool:
    match effect:
        case ChangeEffect.CHILD:
            return category == DiffCategory.METADATA
        case ChangeEffect.WRITE_BACK:
            return not writer
        case ChangeEffect.POSSIBLE:
            return not writer and category in _CONTENT_CATEGORIES
        case _:
            return True


def _explained(kept: set[ChangeEffect], category: DiffCategory) -> Explained:
    if kept & _EXPLAINING[category]:
        return Explained.YES
    if kept & {ChangeEffect.POSSIBLE, ChangeEffect.WRITE_BACK}:
        return Explained.POSSIBLE
    return Explained.NO


__all__ = [
    "FILE_OPERATIONS",
    "FILE_SUB_OPERATIONS",
    "OPENING",
    "PASSIVE_EFFECTS",
    "REGISTRY_OPERATIONS",
    "SUCCESS",
    "SYSTEM_PID",
    "Deed",
    "EventDetail",
    "LogEvent",
    "LogProcess",
    "ProcessSeen",
    "Verdict",
    "concerns_no_change",
    "control_name",
    "effects_of",
    "into_stream_effects",
    "is_advanced_output",
    "is_known_operation",
    "is_system",
    "passive_effect",
    "process_identity",
    "stream_effects",
    "takes_back_deletion",
]
