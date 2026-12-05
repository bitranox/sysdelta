"""Domain vocabulary tests: pinned enum values, record defaults, immutability and error hierarchy."""

from __future__ import annotations

import dataclasses
from enum import StrEnum
from typing import TYPE_CHECKING

import pytest

from sysdelta.domain.enums import (
    Capability,
    DiffCategory,
    EntryKind,
    ExeType,
    ExportFormat,
    HashAlgorithm,
    HashState,
    IncludeGroup,
    NoticeCode,
    SourceKind,
    StoreKind,
)
from sysdelta.domain.errors import (
    DuplicateRootLabelError,
    OutputExistsError,
    RootMismatchError,
    SchemaVersionError,
    StoreAccessError,
    StoreFormatError,
    SysdeltaError,
)
from sysdelta.domain.records import (
    TIME_NS_MAX,
    TIME_NS_MIN,
    FileRecord,
    RootInfo,
    SnapshotMeta,
    SnapshotOptions,
    differing_options,
    stored_time_ns,
)

if TYPE_CHECKING:
    from collections.abc import Callable

#: Every new vocabulary enum with its values in declaration order, exactly as the plan pins them.
PINNED_ENUM_VALUES: tuple[tuple[type[StrEnum], tuple[str, ...]], ...] = (
    (EntryKind, ("file", "dir", "symlink", "other")),
    (HashAlgorithm, ("sha256", "xxh3", "blake3", "none")),
    (HashState, ("hashed", "disabled", "skipped_size", "not_applicable", "error")),
    (SourceKind, ("live", "path")),
    (
        Capability,
        ("mode", "owner", "ctime", "file_id", "nlink", "win_attributes", "birth_time", "acl", "signature"),
    ),
    (ExeType, ("pe", "elf", "macho", "script")),
    (DiffCategory, ("added", "deleted", "modified", "silent", "metadata", "type_changed", "self")),
    (IncludeGroup, ("noise", "volatile", "self")),
    (ExportFormat, ("csv", "jsonl")),
    (StoreKind, ("snapshot", "diff")),
    (
        NoticeCode,
        (
            "output_inside_root",
            "signatures_unavailable",
            "unpaired_root",
            "entry_errors",
            "mounts_skipped",
            "options_differ",
        ),
    ),
)

#: FileRecord fields that are optional and default to None.
OPTIONAL_FILE_RECORD_FIELDS: tuple[str, ...] = (
    "size",
    "mode",
    "uid",
    "gid",
    "owner",
    "group",
    "win_attributes",
    "reparse_tag",
    "link_target",
    "file_id",
    "name_key",
    "nlink",
    "mtime_ns",
    "ctime_ns",
    "atime_ns",
    "birth_ns",
    "acl_hash",
    "acl_text",
    "exe_type",
    "signature",
    "content_hash",
    "text_content",
    "error",
)


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    ("enum_class", "expected"), PINNED_ENUM_VALUES, ids=[enum_class.__name__ for enum_class, _ in PINNED_ENUM_VALUES]
)
def test_every_enum_has_the_pinned_values(enum_class: type[StrEnum], expected: tuple[str, ...]) -> None:
    """Each vocabulary enum is a StrEnum holding exactly the pinned values in the pinned order."""
    assert issubclass(enum_class, StrEnum)
    assert tuple(member.value for member in enum_class) == expected


@pytest.mark.os_agnostic
def test_diff_category_order_is_the_reporting_order() -> None:
    """The diff report walks categories in declaration order: added first, self last."""
    categories = list(DiffCategory)

    assert categories[0] is DiffCategory.ADDED
    assert categories[-1] is DiffCategory.SELF


@pytest.mark.os_agnostic
def test_a_file_record_defaults_to_no_content_fields() -> None:
    """A record built from path and kind alone carries no content and no metadata."""
    record = FileRecord(rel_path="a", kind=EntryKind.DIR)

    assert record.hash_state is HashState.NOT_APPLICABLE
    assert {name: getattr(record, name) for name in OPTIONAL_FILE_RECORD_FIELDS} == dict.fromkeys(
        OPTIONAL_FILE_RECORD_FIELDS
    )
    declared = {field.name for field in dataclasses.fields(FileRecord)}
    assert declared == {"rel_path", "kind", "hash_state", *OPTIONAL_FILE_RECORD_FIELDS}


def _file_record() -> FileRecord:
    return FileRecord(rel_path="a", kind=EntryKind.FILE)


def _root_info() -> RootInfo:
    return RootInfo(
        label="root",
        source_kind=SourceKind.PATH,
        os_path="/tmp/root",
        fs_type=None,
        case_insensitive=False,
        capabilities=frozenset({Capability.MODE}),
    )


def _snapshot_options() -> SnapshotOptions:
    return SnapshotOptions()


def _snapshot_meta() -> SnapshotMeta:
    return SnapshotMeta(
        tool_version="0.0.0",
        host="example",
        os="linux",
        os_release="0",
        started_utc="2026-01-01T00:00:00.000000Z",
        finished_utc="2026-01-01T00:00:01.000000Z",
        hash_algorithm=HashAlgorithm.SHA256,
        options=SnapshotOptions(),
        self_paths=(),
        atime_policy="not_guaranteed",
    )


#: One builder per record type, called inside the test so that collection does not build records.
RECORD_BUILDERS: tuple[Callable[[], object], ...] = (_file_record, _root_info, _snapshot_options, _snapshot_meta)


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    "build_record", RECORD_BUILDERS, ids=["FileRecord", "RootInfo", "SnapshotOptions", "SnapshotMeta"]
)
def test_records_are_frozen(build_record: Callable[[], object]) -> None:
    """Every record refuses attribute assignment after construction."""
    record = build_record()
    assign: Callable[..., object] = type(record).__setattr__

    with pytest.raises(dataclasses.FrozenInstanceError):
        assign(record, "size", 1)


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    "build",
    [FileRecord, RootInfo, SnapshotOptions, SnapshotMeta],
    ids=["FileRecord", "RootInfo", "SnapshotOptions", "SnapshotMeta"],
)
def test_records_accept_keywords_only(build: Callable[..., object]) -> None:
    """Every record refuses positional arguments, so a field reorder cannot shift values silently."""
    with pytest.raises(TypeError, match="positional"):
        build("a", EntryKind.FILE)


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    "error_class",
    [
        OutputExistsError,
        StoreFormatError,
        SchemaVersionError,
        StoreAccessError,
        RootMismatchError,
        DuplicateRootLabelError,
    ],
    ids=lambda value: value.__name__,
)
def test_store_errors_share_one_base(error_class: type[Exception]) -> None:
    """Every sysdelta error derives from SysdeltaError, which is a plain Exception."""
    assert issubclass(error_class, SysdeltaError)
    assert issubclass(SysdeltaError, Exception)


@pytest.mark.os_agnostic
def test_schema_version_error_is_a_store_format_error() -> None:
    """An unsupported schema version is reported as a store format problem."""
    assert issubclass(SchemaVersionError, StoreFormatError)


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (TIME_NS_MAX, TIME_NS_MAX),
        (TIME_NS_MIN, TIME_NS_MIN),
        (TIME_NS_MAX + 1, None),
        (TIME_NS_MIN - 1, None),
        (0, 0),
    ],
)
def test_a_time_is_kept_only_when_it_fits_64_bits(value: int, expected: int | None) -> None:
    assert stored_time_ns(value) == expected


def _meta_with(options: SnapshotOptions, *, hash_algorithm: HashAlgorithm = HashAlgorithm.SHA256) -> SnapshotMeta:
    return SnapshotMeta(
        tool_version="1",
        host="h",
        os="linux",
        os_release="r",
        started_utc="s",
        finished_utc="f",
        hash_algorithm=hash_algorithm,
        options=options,
        self_paths=(),
        atime_policy="not_guaranteed",
    )


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    ("new", "expected"),
    [
        (SnapshotOptions(), ()),
        (SnapshotOptions(max_hash_size=1), ("max_hash_size",)),
        (SnapshotOptions(keep_text_under=1), ("keep_text_under",)),
        (SnapshotOptions(one_file_system=True), ("one_file_system",)),
        (SnapshotOptions(signatures=True), ("signatures",)),
        (SnapshotOptions(excludes=("*.log",)), ("excludes",)),
        (SnapshotOptions(system=True), ("system",)),
        (SnapshotOptions(system=True, max_hash_size=1), ("max_hash_size", "system")),
    ],
)
def test_differing_options_names_each_option_that_differs_in_declaration_order(
    new: SnapshotOptions, expected: tuple[str, ...]
) -> None:
    assert differing_options(_meta_with(SnapshotOptions()), _meta_with(new)) == expected


@pytest.mark.os_agnostic
def test_differing_options_names_the_hash_algorithm_first() -> None:
    old = _meta_with(SnapshotOptions(), hash_algorithm=HashAlgorithm.SHA256)
    new = _meta_with(SnapshotOptions(excludes=("a",)), hash_algorithm=HashAlgorithm.NONE)

    assert differing_options(old, new) == ("hash_algorithm", "excludes")


@pytest.mark.os_agnostic
def test_differing_options_compares_excludes_in_order() -> None:
    old = _meta_with(SnapshotOptions(excludes=("*.log", "!keep.log")))
    new = _meta_with(SnapshotOptions(excludes=("!keep.log", "*.log")))

    assert differing_options(old, new) == ("excludes",)
