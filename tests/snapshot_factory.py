"""Build ``.sdsnap`` files with exactly the records a test states, through the production writer."""

from __future__ import annotations

from typing import TYPE_CHECKING

from sysdelta.adapters.store.snapshot import create_snapshot
from sysdelta.domain.enums import Capability, HashAlgorithm, SourceKind
from sysdelta.domain.records import RootInfo, SnapshotMeta, SnapshotOptions

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path

    from sysdelta.domain.records import FileRecord


def root_info(
    label: str,
    os_path: str,
    *,
    case_insensitive: bool = False,
    capabilities: frozenset[Capability] = frozenset(),
) -> RootInfo:
    """A path root with the given label, path, case rule and capabilities."""
    return RootInfo(
        label=label,
        source_kind=SourceKind.PATH,
        os_path=os_path,
        fs_type=None,
        case_insensitive=case_insensitive,
        capabilities=capabilities,
    )


def write_snapshot(
    path: Path,
    roots: Mapping[RootInfo, Sequence[FileRecord]],
    *,
    hash_algorithm: HashAlgorithm = HashAlgorithm.SHA256,
    self_paths: tuple[str, ...] = (),
    options: SnapshotOptions | None = None,
) -> Path:
    """Write a finished snapshot at *path* holding *roots* in the mapping's order, and return *path*.

    *options* None records the default options.
    """
    writer = create_snapshot(path, force=False)
    try:
        for info, records in roots.items():
            root_id = writer.add_root(info)
            writer.add_files(root_id, records)
        writer.finish(
            SnapshotMeta(
                tool_version="0.0.0",
                host="example-host",
                os="Linux",
                os_release="1.0",
                started_utc="2026-01-01T00:00:00.000000Z",
                finished_utc="2026-01-01T00:00:01.000000Z",
                hash_algorithm=hash_algorithm,
                options=options if options is not None else SnapshotOptions(),
                self_paths=self_paths,
                atime_policy="not_guaranteed",
            )
        )
    finally:
        writer.abort()
    return path


__all__ = ["root_info", "write_snapshot"]
