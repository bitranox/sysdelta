"""Exclude rules of the walker: ``.gitignore`` syntax, the default rules and case folding."""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING

import pytest
from fs_walk_helpers import make_files, walk_records

from sysdelta.application.models import WalkPlan

if TYPE_CHECKING:
    from pathlib import Path


def _walk(path: Path, *excludes: str, ignore_case: bool | None = None) -> set[str]:
    return set(walk_records(path, plan=WalkPlan(excludes=excludes), ignore_case=ignore_case))


@pytest.mark.os_agnostic
def test_a_user_pattern_excludes_matching_files(tmp_path: Path) -> None:
    make_files(tmp_path, "a.tmp", "sub/b.tmp", "c.txt")
    found = _walk(tmp_path, "*.tmp")
    assert "a.tmp" not in found
    assert "sub/b.tmp" not in found
    assert "c.txt" in found


@pytest.mark.os_agnostic
def test_an_excluded_directory_is_not_descended(tmp_path: Path) -> None:
    make_files(tmp_path, "cache/x.txt", "other/cache")
    found = _walk(tmp_path, "cache/")
    assert "cache" not in found
    assert "cache/x.txt" not in found
    assert "other/cache" in found


@pytest.mark.os_agnostic
def test_a_leading_slash_anchors_at_the_root(tmp_path: Path) -> None:
    make_files(tmp_path, "top.txt", "sub/top.txt")
    found = _walk(tmp_path, "/top.txt")
    assert "top.txt" not in found
    assert "sub/top.txt" in found


@pytest.mark.os_agnostic
def test_a_later_negation_re_includes(tmp_path: Path) -> None:
    make_files(tmp_path, "drop.tmp", "keep.tmp")
    found = _walk(tmp_path, "*.tmp", "!keep.tmp")
    assert "drop.tmp" not in found
    assert "keep.tmp" in found


@pytest.mark.os_agnostic
def test_the_swap_file_defaults_apply_at_the_root_only(tmp_path: Path) -> None:
    make_files(tmp_path, "pagefile.sys", "sub/pagefile.sys", "swapfile")
    found = _walk(tmp_path)
    assert "pagefile.sys" not in found
    assert "swapfile" not in found
    assert "sub/pagefile.sys" in found


@pytest.mark.os_agnostic
def test_a_user_negation_can_undo_a_default(tmp_path: Path) -> None:
    make_files(tmp_path, "pagefile.sys")
    assert "pagefile.sys" in _walk(tmp_path, "!/pagefile.sys")


@pytest.mark.os_agnostic
def test_the_pseudo_filesystem_rules_do_not_apply_below_slash(tmp_path: Path) -> None:
    make_files(tmp_path, "proc/stat", "dev/null")
    found = _walk(tmp_path)
    assert {"proc", "proc/stat", "dev", "dev/null"} <= found


@pytest.mark.os_agnostic
def test_gitignore_files_in_the_tree_are_not_read(tmp_path: Path) -> None:
    make_files(tmp_path, "a.txt", "sub/b.txt")
    (tmp_path / ".gitignore").write_text("*\n", encoding="utf-8")
    (tmp_path / "sub" / ".gitignore").write_text("*\n", encoding="utf-8")
    found = _walk(tmp_path)
    assert {".gitignore", "a.txt", "sub", "sub/.gitignore", "sub/b.txt"} <= found


@pytest.mark.os_agnostic
def test_patterns_fold_case_on_a_case_insensitive_root(tmp_path: Path) -> None:
    make_files(tmp_path, "a.tmp", "B.Tmp", "c.txt")
    found = _walk(tmp_path, "*.TMP", ignore_case=True)
    assert "c.txt" in found
    assert "a.tmp" not in found
    assert "B.Tmp" not in found


@pytest.mark.os_agnostic
@pytest.mark.skipif(
    sys.platform == "win32",
    reason="igittigitt matches through wcmatch, which folds case on Windows whatever the root says",
)
def test_patterns_keep_case_on_a_case_sensitive_root(tmp_path: Path) -> None:
    make_files(tmp_path, "a.tmp")
    assert "a.tmp" in _walk(tmp_path, "*.TMP", ignore_case=False)


@pytest.mark.os_agnostic
def test_the_root_itself_is_never_excluded(tmp_path: Path) -> None:
    make_files(tmp_path, "a.txt", "sub/b.txt")
    assert _walk(tmp_path, "*") == {"."}
