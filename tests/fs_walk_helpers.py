"""Shared helpers of the walker tests: describe a ``tmp_path`` root and walk it."""

from __future__ import annotations

from typing import TYPE_CHECKING

from sysdelta.adapters.fs.roots import describe_root
from sysdelta.adapters.fs.walker import walk_files
from sysdelta.application.models import WalkPlan
from sysdelta.domain.enums import SourceKind

if TYPE_CHECKING:
    from pathlib import Path

    from sysdelta.application.ports import WalkFiles
    from sysdelta.domain.records import FileRecord, RootInfo


def root_of(path: Path, *, ignore_case: bool | None = None) -> RootInfo:
    """Describe *path* as a PATH root."""
    return describe_root(str(path), label=None, source_kind=SourceKind.PATH, ignore_case=ignore_case)


def walk_items(
    path: Path,
    *,
    plan: WalkPlan | None = None,
    walker: WalkFiles = walk_files,
    ignore_case: bool | None = None,
) -> list[tuple[str, FileRecord]]:
    """Walk *path* and return every ``(os_path, record)`` item in order."""
    return list(walker(root_of(path, ignore_case=ignore_case), plan=plan or WalkPlan()))


def walk_records(
    path: Path,
    *,
    plan: WalkPlan | None = None,
    walker: WalkFiles = walk_files,
    ignore_case: bool | None = None,
) -> dict[str, FileRecord]:
    """Walk *path* and return the records keyed by ``rel_path``."""
    items = walk_items(path, plan=plan, walker=walker, ignore_case=ignore_case)
    return {record.rel_path: record for _, record in items}


def make_files(base: Path, *rel_paths: str) -> None:
    """Create each ``/``-separated relative path as a small file, with its parents."""
    for rel in rel_paths:
        target = base.joinpath(*rel.split("/"))
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("x", encoding="utf-8")


__all__ = ["make_files", "root_of", "walk_items", "walk_records"]
