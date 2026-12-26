"""What a Process Monitor event changes."""

from __future__ import annotations

import pytest

from sysdelta.domain.enums import ChangeEffect, Explained, SubjectKind
from sysdelta.domain.procmon import (
    FILE_OPERATIONS,
    FILE_SUB_OPERATIONS,
    REGISTRY_OPERATIONS,
    EventDetail,
    LogEvent,
    LogProcess,
    concerns_no_change,
    control_name,
    effects_of,
    into_stream_effects,
    is_advanced_output,
    is_known_operation,
    is_system,
    passive_effect,
    stream_effects,
)

pytestmark = pytest.mark.os_agnostic

CREATE, WRITE, METADATA = ChangeEffect.CREATE, ChangeEffect.WRITE, ChangeEffect.METADATA
SECURITY, DELETE, RENAME = ChangeEffect.SECURITY, ChangeEffect.DELETE, ChangeEffect.RENAME
LINK, HIVE, WRITE_BACK = ChangeEffect.LINK, ChangeEffect.HIVE, ChangeEffect.WRITE_BACK

NO_DETAIL = EventDetail()
NEW_NAME = EventDetail(new_path="C:\\work\\b.txt")
SIZE_OPERATIONS = ("SetEndOfFileInformationFile", "SetAllocationInformationFile", "SetValidDataLengthInformationFile")

#: The controls that change a file: their numbers in winioctl.h and what they do.
CONTROLS = (
    (0x900A4, "FSCTL_SET_REPARSE_POINT", METADATA),
    (0x900AC, "FSCTL_DELETE_REPARSE_POINT", METADATA),
    (0x9C040, "FSCTL_SET_COMPRESSION", METADATA),
    (0x900D7, "FSCTL_SET_ENCRYPTION", METADATA),
    (0x900C4, "FSCTL_SET_SPARSE", METADATA),
    (0x980C8, "FSCTL_SET_ZERO_DATA", WRITE),
    (0x98268, "FSCTL_OFFLOAD_WRITE", WRITE),
    (0x98344, "FSCTL_DUPLICATE_EXTENTS_TO_FILE", WRITE),
    (0x900DF, "FSCTL_WRITE_RAW_ENCRYPTED", WRITE),
)


def make_event(operation: str, detail: EventDetail = NO_DETAIL, *, result: str = "SUCCESS") -> LogEvent:
    return LogEvent(
        process=0,
        operation=operation,
        path="C:\\work\\a.txt",
        result=result,
        detail=detail,
        time="2026-01-01T00:00:00Z",
        time_ns=None,
    )


CHANGING = [
    ("CreateFile", EventDetail(open_result="Created"), (CREATE,)),
    ("CreateFile", EventDetail(open_result="Superseded"), (CREATE,)),
    ("CreateFile", EventDetail(open_result="Overwritten"), (WRITE,)),
    ("CreateFile", EventDetail(open_result="Opened", delete_on_close=True), (DELETE,)),
    ("CreateFile", EventDetail(open_result="Created", delete_on_close=True), (CREATE, DELETE)),
    ("WriteFile", NO_DETAIL, (WRITE,)),
    *((operation, NO_DETAIL, (WRITE,)) for operation in SIZE_OPERATIONS),
    ("SetBasicInformationFile", NO_DETAIL, (METADATA,)),
    ("SetEAFile", NO_DETAIL, (METADATA,)),
    ("SetShortNameInformation", NO_DETAIL, (METADATA,)),
    ("SetSecurityFile", NO_DETAIL, (SECURITY,)),
    ("RegSetKeySecurity", NO_DETAIL, (SECURITY,)),
    ("SetRenameInformationFile", NEW_NAME, (RENAME,)),
    ("SetRenameInformationEx", NEW_NAME, (RENAME,)),
    ("SetRenameInformationExBypassAccessCheck", NEW_NAME, (RENAME,)),
    ("RegRenameKey", EventDetail(new_path="New"), (RENAME,)),
    ("SetLinkInformationFile", NEW_NAME, (LINK,)),
    ("SetDispositionInformationFile", EventDetail(delete=True), (DELETE,)),
    ("SetDispositionInformationEx", EventDetail(delete=True), (DELETE,)),
    *(("FileSystemControl", EventDetail(control=name), (effect,)) for _, name, effect in CONTROLS),
    ("RegCreateKey", EventDetail(key_created=True), (CREATE,)),
    ("RegSetValue", NO_DETAIL, (WRITE,)),
    ("RegDeleteValue", NO_DETAIL, (DELETE,)),
    ("RegDeleteKey", NO_DETAIL, (DELETE,)),
    ("RegSetInfoKey", NO_DETAIL, (METADATA,)),
    ("RegLoadKey", NO_DETAIL, (HIVE,)),
    ("RegUnloadKey", NO_DETAIL, (HIVE,)),
]


@pytest.mark.parametrize(("operation", "detail", "effects"), CHANGING)
def test_a_successful_event_changes_what_its_operation_says(
    operation: str, detail: EventDetail, effects: tuple[ChangeEffect, ...]
) -> None:
    assert effects_of(make_event(operation, detail), by_system=False) == effects


@pytest.mark.parametrize(("operation", "detail", "effects"), CHANGING)
def test_a_failed_event_changes_nothing(operation: str, detail: EventDetail, effects: tuple[ChangeEffect, ...]) -> None:
    assert effects_of(make_event(operation, detail, result="ACCESS DENIED"), by_system=False) == ()


@pytest.mark.parametrize(
    ("operation", "detail"),
    [
        ("CreateFile", EventDetail(open_result="Opened")),
        ("CreateFile", NO_DETAIL),
        ("SetRenameInformationFile", NO_DETAIL),
        ("SetRenameInformationEx", NO_DETAIL),
        ("SetRenameInformationExBypassAccessCheck", NO_DETAIL),
        ("RegRenameKey", NO_DETAIL),
        ("SetLinkInformationFile", NO_DETAIL),
        ("SetDispositionInformationFile", EventDetail(delete=False)),
        ("SetDispositionInformationFile", NO_DETAIL),
        ("SetDispositionInformationEx", EventDetail(delete=False)),
        ("FileSystemControl", EventDetail(control="0x900a8")),
        ("FileSystemControl", NO_DETAIL),
        ("RegCreateKey", NO_DETAIL),
        ("ReadFile", NO_DETAIL),
        ("CloseFile", NO_DETAIL),
        ("RegQueryValue", NO_DETAIL),
        ("RegOpenKey", NO_DETAIL),
        ("NoSuchOperation", NO_DETAIL),
    ],
)
def test_an_event_that_only_looks_changes_nothing(operation: str, detail: EventDetail) -> None:
    assert effects_of(make_event(operation, detail), by_system=False) == ()


@pytest.mark.parametrize(
    ("protection", "result", "effects"),
    [
        ("PAGE_READWRITE", "SUCCESS", (ChangeEffect.POSSIBLE,)),
        ("PAGE_EXECUTE_READWRITE|PAGE_NOCACHE", "SUCCESS", (ChangeEffect.POSSIBLE,)),
        ("PAGE_READWRITE", "FILE LOCKED WITH WRITERS", (ChangeEffect.POSSIBLE,)),
        ("PAGE_READWRITE", "FILE LOCKED WITH ONLY READERS", ()),
        ("PAGE_READWRITE", "ACCESS DENIED", ()),
        ("PAGE_READONLY", "SUCCESS", ()),
        ("PAGE_WRITECOPY", "SUCCESS", ()),
        (None, "SUCCESS", ()),
    ],
)
def test_only_a_mapping_for_writing_can_have_changed_the_file(
    protection: str | None, result: str, effects: tuple[ChangeEffect, ...]
) -> None:
    event = make_event("CreateFileMapping", EventDetail(page_protection=protection), result=result)
    assert effects_of(event, by_system=False) == effects


@pytest.mark.parametrize(
    ("operation", "detail", "effects"),
    [
        ("WriteFile", EventDetail(paging=True), (WRITE_BACK,)),
        ("WriteFile", NO_DETAIL, (WRITE,)),
        *((operation, NO_DETAIL, (WRITE_BACK,)) for operation in SIZE_OPERATIONS),
        ("SetRenameInformationFile", NEW_NAME, (RENAME,)),
        ("CreateFile", EventDetail(open_result="Created"), (CREATE,)),
        ("RegSetValue", NO_DETAIL, (WRITE,)),
    ],
)
def test_system_writes_back_only_what_the_memory_manager_writes(
    operation: str, detail: EventDetail, effects: tuple[ChangeEffect, ...]
) -> None:
    assert effects_of(make_event(operation, detail), by_system=True) == effects


def test_a_paging_write_of_a_program_is_its_own() -> None:
    assert effects_of(make_event("WriteFile", EventDetail(paging=True)), by_system=False) == (WRITE,)


@pytest.mark.parametrize("operation", ["WriteFile", *SIZE_OPERATIONS])
def test_a_failed_write_of_system_changes_nothing(operation: str) -> None:
    event = make_event(operation, EventDetail(paging=True), result="DISK FULL")
    assert effects_of(event, by_system=True) == ()


@pytest.mark.parametrize(
    ("name", "pid", "expected"),
    [
        ("System", 4, True),
        ("renamed", 4, True),
        ("System", None, True),
        ("System", 999, False),
        ("app.exe", None, False),
    ],
)
def test_system_is_known_by_its_number_and_without_one_by_its_name(name: str, pid: int | None, expected: bool) -> None:
    assert is_system(LogProcess(name=name, pid=pid)) is expected


@pytest.mark.parametrize(
    ("effects", "expected"),
    [
        ((), ()),
        ((CREATE, DELETE), (METADATA,)),
        ((WRITE,), (METADATA,)),
        ((RENAME,), (METADATA,)),
        ((WRITE, METADATA), (METADATA,)),
        ((SECURITY,), (SECURITY,)),
        ((WRITE_BACK,), (WRITE_BACK,)),
        ((ChangeEffect.POSSIBLE,), (ChangeEffect.POSSIBLE,)),
    ],
)
def test_a_change_of_a_stream_is_metadata_of_its_file(
    effects: tuple[ChangeEffect, ...], expected: tuple[ChangeEffect, ...]
) -> None:
    assert stream_effects(effects) == expected


@pytest.mark.parametrize(
    ("effects", "expected"),
    [((RENAME,), (WRITE,)), ((ChangeEffect.LINK,), (METADATA,)), ((WRITE, RENAME), (WRITE,)), ((), ())],
)
def test_a_file_that_becomes_a_stream_of_itself_keeps_its_name_and_loses_its_content(
    effects: tuple[ChangeEffect, ...], expected: tuple[ChangeEffect, ...]
) -> None:
    assert into_stream_effects(effects) == expected


@pytest.mark.parametrize(
    "result",
    [
        "SUCCESS",
        "BUFFER OVERFLOW",
        "NO MORE ENTRIES",
        "NO MORE FILES",
        "END OF FILE",
        "REPARSE",
        "FAST IO DISALLOWED",
        "FILE LOCKED WITH WRITERS",
        "FILE LOCKED WITH ONLY READERS",
        "NOTIFY ENUM DIR",
    ],
)
def test_a_result_that_only_ends_a_read_is_no_failure(result: str) -> None:
    assert passive_effect(make_event("ReadFile", result=result)) is ChangeEffect.READ


@pytest.mark.parametrize("result", ["ACCESS DENIED", "NAME NOT FOUND", "0xC0000022", ""])
def test_any_other_result_is_a_failed_attempt(result: str) -> None:
    assert passive_effect(make_event("ReadFile", result=result)) is ChangeEffect.FAILED


@pytest.mark.parametrize(("code", "name"), [(code, name) for code, name, _ in CONTROLS])
def test_a_control_that_changes_a_file_has_its_name(code: int, name: str) -> None:
    assert control_name(code) == name


def test_any_other_control_is_its_number() -> None:
    assert control_name(0x900A8) == "0x900a8"


@pytest.mark.parametrize(
    "name",
    [
        *REGISTRY_OPERATIONS.values(),
        *FILE_OPERATIONS.values(),
        "SetRenameInformationEx",
        "QueryDirectory",
        "LockFile",
        "QueryInformationVolume",
        "SetLabelInformationVolume",
        "QueryStandardInformationFile",
        "StartDevice",
        "Process Start",
        "Process Exit",
        "Thread Create",
        "Load Image",
        "TCP Send",
        "UDP Receive",
        "Process Profiling",
        "Debug Output Profiling",
    ],
)
def test_the_operations_of_process_monitor_are_known(name: str) -> None:
    assert is_known_operation(name)


@pytest.mark.parametrize("name", [operation for operation, _, _ in CHANGING] + ["CreateFileMapping"])
def test_every_operation_with_a_rule_is_known(name: str) -> None:
    assert is_known_operation(name)


@pytest.mark.parametrize("name", ["", "Datei schreiben", "writefile", "Send", "IRP_MJ_CREATE"])
def test_any_other_name_is_unknown(name: str) -> None:
    assert not is_known_operation(name)


@pytest.mark.parametrize("name", ["Process Start", "Thread Exit", "Load Image", "TCP Send", "UDP Unknown"])
def test_an_event_of_a_process_a_thread_or_the_network_concerns_no_change(name: str) -> None:
    assert concerns_no_change(name)


@pytest.mark.parametrize("name", ["WriteFile", "RegSetValue", "CloseFile", "IRP_MJ_CLOSE", "<Unknown>", "New", ""])
def test_any_other_event_may_concern_a_change(name: str) -> None:
    assert not concerns_no_change(name)


def test_the_operation_numbers_are_those_of_a_pml_log() -> None:
    assert (len(REGISTRY_OPERATIONS), len(FILE_OPERATIONS)) == (18, 48)
    assert [REGISTRY_OPERATIONS[number] for number in (1, 4, 14, 17)] == [
        "RegCreateKey",
        "RegSetValue",
        "RegRenameKey",
        "RegQueryKeySecurity",
    ]
    assert [FILE_OPERATIONS[number] for number in (19, 20, 24, 26, 33, 41, 47)] == [
        "CreateFileMapping",
        "CreateFile",
        "WriteFile",
        "SetInformationFile",
        "FileSystemControl",
        "SetSecurityFile",
        "PlugAndPlay",
    ]


def test_the_sub_operation_numbers_are_those_of_a_pml_log() -> None:
    assert sorted(FILE_SUB_OPERATIONS) == [25, 26, 30, 31, 32, 37, 47]
    numbers = (4, 10, 11, 13, 19, 20, 39, 40, 64, 65, 66)
    assert [FILE_SUB_OPERATIONS[26][number] for number in numbers] == [
        "SetBasicInformationFile",
        "SetRenameInformationFile",
        "SetLinkInformationFile",
        "SetDispositionInformationFile",
        "SetAllocationInformationFile",
        "SetEndOfFileInformationFile",
        "SetValidDataLengthInformationFile",
        "SetShortNameInformation",
        "SetDispositionInformationEx",
        "SetRenameInformationEx",
        "SetRenameInformationExBypassAccessCheck",
    ]


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("IRP_MJ_CREATE", True),
        ("IRP_MJ_WRITE", True),
        ("IRP_MJ_SET_INFORMATION", True),
        ("IRP_MJ_CLOSE", False),
        ("FASTIO_MDL_READ_COMPLETE", False),
        ("CreateFile", False),
    ],
)
def test_advanced_output_is_known_by_names_a_normal_log_never_has(name: str, expected: bool) -> None:
    assert is_advanced_output(name) is expected


def test_the_enum_values_are_pinned() -> None:
    assert [member.value for member in SubjectKind] == ["file", "key", "value"]
    assert [member.value for member in Explained] == ["yes", "possible", "no"]
    assert [member.value for member in ChangeEffect] == [
        "create",
        "write",
        "metadata",
        "security",
        "delete",
        "rename",
        "link",
        "hive",
        "child",
        "write_back",
        "possible",
        "read",
        "failed",
    ]
