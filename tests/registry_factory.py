"""Builds snapshots with registry roots for the store tests."""

from __future__ import annotations

import hashlib
from typing import TYPE_CHECKING

from sysdelta.adapters.store.snapshot import create_snapshot
from sysdelta.domain.enums import HashAlgorithm, SourceKind
from sysdelta.domain.records import RootInfo, SnapshotMeta, SnapshotOptions
from sysdelta.domain.registry import RegistryKeyRecord, RegistryValueRecord

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path

    from sysdelta.domain.registry import RegistryItem


def key(number: int, path: str, *, last_write: int | None = 1) -> RegistryKeyRecord:
    """A key that was read whole."""
    return RegistryKeyRecord(key_no=number, path=path, last_write=last_write)


def value(number: int, name: str, data: bytes = b"1", *, reg_type: int = 3, kept: bool = True) -> RegistryValueRecord:
    """A value of the key *number*; with ``kept=False`` its data was too large to keep."""
    digest = hashlib.sha256(data).digest()
    stored = data if kept else None
    return RegistryValueRecord(
        key_no=number, name=name, reg_type=reg_type, size=len(data), data=stored, data_hash=digest
    )


def write_registry_snapshot(
    path: Path,
    roots: Mapping[str, Sequence[RegistryItem]],
    *,
    source_kind: SourceKind = SourceKind.HIVE,
    self_programs: tuple[str, ...] = (),
    host: str = "h",
) -> Path:
    """Write a snapshot whose roots are registry hives, by label."""
    writer = create_snapshot(path, force=False)
    for label, items in roots.items():
        info = RootInfo(
            label=label,
            source_kind=source_kind,
            os_path="/tmp/x",
            fs_type=None,
            case_insensitive=True,
            capabilities=frozenset(),
        )
        root_id = writer.add_root(info)
        for item in items:
            writer.add_registry_items(root_id, [item])
    writer.finish(
        SnapshotMeta(
            tool_version="1",
            host=host,
            os="linux",
            os_release="1",
            started_utc="a",
            finished_utc="b",
            hash_algorithm=HashAlgorithm.SHA256,
            options=SnapshotOptions(),
            self_paths=(),
            self_programs=self_programs,
            atime_policy="x",
        )
    )
    return path
