"""The whole workflow: snap, change the tree, snap again, diff, show and export.

The first test runs every step through ``python -m sysdelta`` in its own process. Its argv lists
are literals with paths relative to the working directory the step runs in: ruff's S603 accepts a
subprocess argv only when every element is a literal or ``sys.executable``, and the command makes
every path absolute against that directory itself. The other tests drive the same commands through
the CLI with the real adapters (``build_testing``).

An untouched file may still show one change: where ``O_NOATIME`` does not exist (macOS, Windows)
the first snapshot's read moves its access time. Such a row, ``metadata`` with only ``atime_ns``
changed, is the one row the control files may have; any other row for them fails.
"""

from __future__ import annotations

import csv
import json
import os
import sqlite3
import subprocess
import sys
from typing import TYPE_CHECKING, Any

import pytest

from sysdelta.adapters import cli as cli_mod
from sysdelta.composition import build_testing

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping
    from pathlib import Path

    from click.testing import CliRunner, Result

CONTROL = "keep.txt"
#: The category each mutation of ``_mutate`` must produce.
EXPECTED_CATEGORIES = {
    "new.txt": "added",
    "gone.txt": "deleted",
    "grow.txt": "modified",
    "same.txt": "silent",
    "touch.txt": "metadata",
    "swap.txt": "type_changed",
}
#: The categories a file whose content and mtime are identical on both sides must not get.
CONTENT_CATEGORIES = frozenset({"added", "deleted", "modified", "silent"})
ONE_SECOND_NS = 1_000_000_000


def _write_tree(root: Path) -> None:
    root.mkdir(parents=True)
    for name, text in (
        (CONTROL, "control\n"),
        ("gone.txt", "to be deleted\n"),
        ("grow.txt", "short\n"),
        ("same.txt", "aaaa\n"),
        ("touch.txt", "touched\n"),
        ("swap.txt", "becomes a directory\n"),
    ):
        (root / name).write_text(text, encoding="utf-8")


def _bump_mtime(path: Path, before: os.stat_result) -> None:
    """Move *path*'s mtime one second past *before*, so a coarse clock cannot hide the change."""
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns + ONE_SECOND_NS))


def _mutate(root: Path) -> None:
    (root / "new.txt").write_text("fresh\n", encoding="utf-8")
    (root / "gone.txt").unlink()
    grow_stat = (root / "grow.txt").stat()
    (root / "grow.txt").write_text("a much longer content\n", encoding="utf-8")
    _bump_mtime(root / "grow.txt", grow_stat)
    same_stat = (root / "same.txt").stat()
    (root / "same.txt").write_text("bbbb\n", encoding="utf-8")
    os.utime(root / "same.txt", ns=(same_stat.st_atime_ns, same_stat.st_mtime_ns))
    _bump_mtime(root / "touch.txt", (root / "touch.txt").stat())
    (root / "swap.txt").unlink()
    (root / "swap.txt").mkdir()


def _is_absent_or_atime_only(rows: Iterable[Mapping[str, Any]], rel_path: str) -> bool:
    """True when *rel_path* has no row, or only an access-time ``metadata`` row."""
    return all(
        row["category"] == "metadata" and list(row["changed"]) == ["atime_ns"]
        for row in rows
        if row["rel_path"] == rel_path
    )


def _categories(rows: Iterable[Mapping[str, Any]]) -> dict[str, str]:
    return {row["rel_path"]: row["category"] for row in rows if row["rel_path"] in EXPECTED_CATEGORIES}


# ======================== Through python -m sysdelta ========================


def _snap_before(cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "sysdelta", "snap", "-o", "before.sdsnap", "--path", "t=tree", "--json"],
        cwd=cwd,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )


def _snap_after(cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "sysdelta", "snap", "-o", "after.sdsnap", "--path", "t=tree", "--json"],
        cwd=cwd,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )


def _diff(cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "sysdelta", "diff", "before.sdsnap", "after.sdsnap", "-o", "out.sddiff", "--json"],
        cwd=cwd,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )


def _show(cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "sysdelta", "show", "out.sddiff", "--json"],
        cwd=cwd,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )


def _export_jsonl(cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "sysdelta", "export", "out.sddiff", "--format", "jsonl", "-o", "out.jsonl"],
        cwd=cwd,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )


def _export_csv(cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "sysdelta", "export", "out.sddiff", "--format", "csv", "-o", "out.csv"],
        cwd=cwd,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )


def _csv_rows(path: Path) -> list[dict[str, Any]]:
    """The CSV export's rows, ``changed`` split back into its list (CSV joins it with ``;``)."""
    with path.open(encoding="utf-8-sig", newline="") as handle:
        rows: list[dict[str, Any]] = list(csv.DictReader(handle, strict=True))
    for row in rows:
        row["changed"] = row["changed"].split(";") if row["changed"] else []
    return rows


@pytest.mark.os_agnostic
def test_the_whole_workflow_through_the_module_entry_point(tmp_path: Path) -> None:
    _write_tree(tmp_path / "tree")
    before = _snap_before(tmp_path)
    _mutate(tmp_path / "tree")
    after = _snap_after(tmp_path)
    diff = _diff(tmp_path)
    show = _show(tmp_path)
    export_jsonl = _export_jsonl(tmp_path)
    export_csv = _export_csv(tmp_path)

    steps = {"before": before, "after": after, "diff": diff, "show": show, "jsonl": export_jsonl, "csv": export_csv}
    assert {name: step.returncode for name, step in steps.items()} == dict.fromkeys(steps, 0), {
        name: step.stderr for name, step in steps.items()
    }
    changes = json.loads(diff.stdout)["data"]["changes"]
    shown = json.loads(show.stdout)["data"]["rows"]
    jsonl_lines = (tmp_path / "out.jsonl").read_text(encoding="utf-8").splitlines()
    exported = [json.loads(line) for line in jsonl_lines]
    csv_rows = _csv_rows(tmp_path / "out.csv")

    assert _categories(exported) == EXPECTED_CATEGORIES
    assert _categories(shown) == EXPECTED_CATEGORIES
    assert _categories(csv_rows) == EXPECTED_CATEGORIES
    assert _is_absent_or_atime_only(exported, CONTROL)
    assert _is_absent_or_atime_only(shown, CONTROL)
    assert _is_absent_or_atime_only(csv_rows, CONTROL)
    assert len(jsonl_lines) == changes


# ======================== Through the CLI with the real adapters ========================


def _cli(runner: CliRunner, *args: str) -> Result:
    return runner.invoke(cli_mod.cli, list(args), obj=build_testing)


def _snap_json(runner: CliRunner, output: Path, root: str) -> dict[str, Any]:
    result = _cli(runner, "snap", "-o", str(output), "--path", root, "--json")
    assert result.exit_code == 0, result.output
    envelope: dict[str, Any] = json.loads(result.stdout)
    return envelope


def _diff_json(runner: CliRunner, old: Path, new: Path, output: Path) -> dict[str, Any]:
    result = _cli(runner, "diff", str(old), str(new), "-o", str(output), "--json")
    assert result.exit_code == 0, result.output
    envelope: dict[str, Any] = json.loads(result.stdout)
    return envelope


def _diff_rows(path: Path) -> list[dict[str, Any]]:
    connection = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    try:
        stored = list(connection.execute("SELECT rel_path, category, changed FROM changes ORDER BY change_id"))
    finally:
        connection.close()
    return [
        {"rel_path": row["rel_path"], "category": row["category"], "changed": json.loads(row["changed"])}
        for row in stored
    ]


def _warning_codes(envelope: Mapping[str, Any]) -> list[str]:
    return [warning["code"] for warning in envelope["warnings"]]


@pytest.mark.os_agnostic
def test_every_category_has_a_negative_control(cli_runner: CliRunner, tmp_path: Path) -> None:
    tree = tmp_path / "tree"
    _write_tree(tree)
    old, new, output = tmp_path / "old.sdsnap", tmp_path / "new.sdsnap", tmp_path / "out.sddiff"
    _snap_json(cli_runner, old, f"t={tree}")
    _snap_json(cli_runner, new, f"t={tree}")

    envelope = _diff_json(cli_runner, old, new, output)
    rows = _diff_rows(output)

    assert [row for row in rows if (row["category"], row["changed"]) != ("metadata", ["atime_ns"])] == []
    assert envelope["data"]["summary"] == dict.fromkeys(envelope["data"]["summary"], 0)
    assert envelope["data"]["summary"]


@pytest.mark.os_agnostic
def test_snapshots_of_one_tree_under_two_spellings_pair(cli_runner: CliRunner, tmp_path: Path) -> None:
    tree = tmp_path / "tree"
    _write_tree(tree)
    old, new = tmp_path / "old.sdsnap", tmp_path / "new.sdsnap"

    plain = _snap_json(cli_runner, old, str(tree))
    dotted = _snap_json(cli_runner, new, f"{tree}/./")
    envelope = _diff_json(cli_runner, old, new, tmp_path / "out.sddiff")

    assert [root["label"] for root in dotted["data"]["roots"]] == [root["label"] for root in plain["data"]["roots"]]
    assert [root["paired"] for root in envelope["data"]["roots"]] == [True]
    assert "unpaired_root" not in _warning_codes(envelope)


@pytest.mark.os_agnostic
def test_a_label_pairs_two_different_directories(cli_runner: CliRunner, tmp_path: Path) -> None:
    first, second = tmp_path / "first", tmp_path / "second"
    for copy in (first, second):
        _write_tree(copy)
        os.utime(copy / CONTROL, ns=(1_700_000_000 * ONE_SECOND_NS, 1_700_000_000 * ONE_SECOND_NS))
    (second / "only_second.txt").write_text("only here\n", encoding="utf-8")
    (second / "grow.txt").write_text("longer in the second copy\n", encoding="utf-8")
    _bump_mtime(second / "grow.txt", (first / "grow.txt").stat())
    old, new, output = tmp_path / "old.sdsnap", tmp_path / "new.sdsnap", tmp_path / "out.sddiff"
    _snap_json(cli_runner, old, f"t={first}")
    _snap_json(cli_runner, new, f"t={second}")

    envelope = _diff_json(cli_runner, old, new, output)
    categories = {row["rel_path"]: row["category"] for row in _diff_rows(output)}

    assert [(root["label"], root["paired"]) for root in envelope["data"]["roots"]] == [("t", True)]
    assert "unpaired_root" not in _warning_codes(envelope)
    assert (categories.get("only_second.txt"), categories.get("grow.txt")) == ("added", "modified")
    assert categories.get(CONTROL) not in CONTENT_CATEGORIES
