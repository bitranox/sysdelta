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
    EntrySetOption,
    ExeType,
    ExportFormat,
    HashAlgorithm,
    HashOption,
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
    differing_entry_set_options,
    differing_hash_options,
    fits_signed_64,
    hashes_comparable,
)

if TYPE_CHECKING:
    from collections.abc import Callable

#: Every new vocabulary enum with its values in declaration order, exactly as the plan pins them.
PINNED_ENUM_VALUES: tuple[tuple[type[StrEnum], tuple[str, ...]], ...] = (
    (EntryKind, ("file", "dir", "symlink", "other")),
    (HashAlgorithm, ("sha256", "xxh3", "blake3", "none")),
    (HashState, ("hashed", "disabled", "skipped_size", "not_applicable", "error")),
    (SourceKind, ("live", "path", "registry", "hive")),
    (
        Capability,
        ("mode", "owner", "ctime", "file_id", "nlink", "win_attributes", "birth_time", "acl", "signature"),
    ),
    (ExeType, ("pe", "elf", "macho", "script")),
    (DiffCategory, ("added", "deleted", "modified", "silent", "metadata", "type_changed", "self")),
    (IncludeGroup, ("noise", "volatile", "self")),
    (ExportFormat, ("csv", "jsonl")),
    (StoreKind, ("snapshot", "diff", "procmon")),
    (
        NoticeCode,
        (
            "output_inside_root",
            "signatures_unavailable",
            "unpaired_root",
            "entry_errors",
            "mounts_skipped",
            "options_differ",
            "leftover_partials",
            "registry_unread",
            "hive_not_recovered",
            "hive_damaged",
            "hive_missing",
            "protected_hives",
            "log_no_events",
            "log_other_host",
            "log_no_overlap",
            "log_without_dates",
            "log_user_unknown",
            "log_damaged_events",
            "log_unknown_operations",
            "log_no_windows_root",
            "log_root_unseen",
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
@pytest.mark.parametrize("value", [TIME_NS_MAX, TIME_NS_MIN, 0])
def test_a_time_inside_64_bits_fits_a_store_column(value: int) -> None:
    assert fits_signed_64(value)


@pytest.mark.os_agnostic
@pytest.mark.parametrize("value", [TIME_NS_MAX + 1, TIME_NS_MIN - 1])
def test_a_time_beyond_64_bits_does_not_fit_a_store_column(value: int) -> None:
    assert not fits_signed_64(value)


#: The options that change only what is recorded about an entry, or which roots a run has: a
#: difference in them warns of nothing.
UNWARNED_OPTIONS: frozenset[str] = frozenset({"keep_text_under", "signatures", "system"})


@pytest.mark.os_agnostic
def test_every_snapshot_option_is_classified_as_entry_set_hash_or_unwarned() -> None:
    names = {field.name for field in dataclasses.fields(SnapshotOptions)}
    entry_set = {option.value for option in EntrySetOption}
    # hash_algorithm is a SnapshotMeta field, not an option field.
    hash_options = {option.value for option in HashOption} - {"hash_algorithm"}

    assert entry_set | hash_options | UNWARNED_OPTIONS == names
    assert len(entry_set) + len(hash_options) + len(UNWARNED_OPTIONS) == len(names)


@pytest.mark.os_agnostic
def test_every_hash_option_names_a_field_of_the_snapshot_meta_or_its_options() -> None:
    meta_names = {field.name for field in dataclasses.fields(SnapshotMeta)}
    option_names = {field.name for field in dataclasses.fields(SnapshotOptions)}

    assert all(option.value in meta_names | option_names for option in HashOption)


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    ("new", "expected"),
    [
        (SnapshotOptions(), ()),
        (SnapshotOptions(max_hash_size=1), ()),
        (SnapshotOptions(keep_text_under=1), ()),
        (SnapshotOptions(signatures=True), ()),
        (SnapshotOptions(system=True), ()),
        (SnapshotOptions(one_file_system=True), (EntrySetOption.ONE_FILE_SYSTEM,)),
        (SnapshotOptions(excludes=("*.log",)), (EntrySetOption.EXCLUDES,)),
        (
            SnapshotOptions(excludes=("*.log",), one_file_system=True, keep_text_under=1),
            (EntrySetOption.ONE_FILE_SYSTEM, EntrySetOption.EXCLUDES),
        ),
    ],
)
def test_differing_entry_set_options_names_only_options_that_change_the_entry_set(
    new: SnapshotOptions, expected: tuple[EntrySetOption, ...]
) -> None:
    assert differing_entry_set_options(SnapshotOptions(), new) == expected


@pytest.mark.os_agnostic
def test_differing_entry_set_options_compares_excludes_in_order() -> None:
    old = SnapshotOptions(excludes=("*.log", "!keep.log"))
    new = SnapshotOptions(excludes=("!keep.log", "*.log"))

    assert differing_entry_set_options(old, new) == (EntrySetOption.EXCLUDES,)


def _meta(*, algorithm: HashAlgorithm = HashAlgorithm.SHA256, max_hash_size: int | None = None) -> SnapshotMeta:
    return dataclasses.replace(
        _snapshot_meta(), hash_algorithm=algorithm, options=SnapshotOptions(max_hash_size=max_hash_size)
    )


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    ("old", "new", "expected"),
    [
        (HashAlgorithm.SHA256, HashAlgorithm.SHA256, True),
        (HashAlgorithm.XXH3, HashAlgorithm.XXH3, True),
        (HashAlgorithm.SHA256, HashAlgorithm.BLAKE3, False),
        (HashAlgorithm.NONE, HashAlgorithm.NONE, False),
        (HashAlgorithm.NONE, HashAlgorithm.SHA256, False),
    ],
)
def test_hashes_are_comparable_only_under_one_algorithm_that_hashes(
    old: HashAlgorithm, new: HashAlgorithm, expected: bool
) -> None:
    assert hashes_comparable(_meta(algorithm=old), _meta(algorithm=new)) is expected


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    ("old", "new", "expected"),
    [
        (_meta, lambda: _meta(max_hash_size=None), ()),
        (lambda: _meta(max_hash_size=5), lambda: _meta(max_hash_size=5), ()),
        (_meta, lambda: _meta(algorithm=HashAlgorithm.XXH3), (HashOption.HASH_ALGORITHM,)),
        (_meta, lambda: _meta(max_hash_size=5), (HashOption.MAX_HASH_SIZE,)),
        (lambda: _meta(max_hash_size=5), lambda: _meta(max_hash_size=6), (HashOption.MAX_HASH_SIZE,)),
        (_meta, lambda: _meta(algorithm=HashAlgorithm.XXH3, max_hash_size=5), (HashOption.HASH_ALGORITHM,)),
        (
            lambda: _meta(algorithm=HashAlgorithm.NONE),
            lambda: _meta(algorithm=HashAlgorithm.NONE, max_hash_size=5),
            (),
        ),
    ],
    ids=["equal", "equal-limits", "algorithm", "limit-added", "limit-changed", "algorithm-wins", "no-hashing"],
)
def test_differing_hash_options_names_what_keeps_files_from_a_content_compare(
    old: Callable[[], SnapshotMeta], new: Callable[[], SnapshotMeta], expected: tuple[HashOption, ...]
) -> None:
    assert differing_hash_options(old(), new()) == expected
