"""What ``snap``, ``diff``, ``show`` and ``export`` write on stderr at the bundled console log level.

Without ``--json`` each warning is one ``Warning: <message>`` line on stderr and a failure is one
``Error: <message>`` line; nothing else reaches stderr at the bundled default level (WARNING). A
user who asks for INFO (``LOG_CONSOLE_LEVEL`` or ``--set lib_log_rich.console_level``) gets the
commands' log lines back, the ``... failed`` records included.

Each test runs the real CLI in a subprocess (``run_isolated_cli``): the in-process test runtime
logs at ERROR whatever the configuration says, so only a real start reads the bundled level.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from isolated_cli import run_isolated_cli

if TYPE_CHECKING:
    import subprocess
    from pathlib import Path

_TAKING = "Taking snapshot"
_FAILED = "Snapshot failed"
_PINNED_PREFIXES = ("Warning: ", "Error: ")


def _foreign_lines(result: subprocess.CompletedProcess[str]) -> list[str]:
    """The stderr lines that are neither a ``Warning:`` nor an ``Error:`` line."""
    return [line for line in result.stderr.splitlines() if line.strip() and not line.startswith(_PINNED_PREFIXES)]


def _tree(cwd: Path) -> None:
    tree = cwd / "tree"
    tree.mkdir()
    (tree / "a.txt").write_text("a\n", encoding="utf-8")


@pytest.mark.os_agnostic
def test_the_four_commands_write_nothing_but_their_output_on_success(tmp_path: Path) -> None:
    _tree(tmp_path)
    steps = {
        "snap old": run_isolated_cli(tmp_path, "snap", "-o", "old.sdsnap", "--path", "tree"),
        "snap new": run_isolated_cli(tmp_path, "snap", "-o", "new.sdsnap", "--path", "tree"),
        "diff": run_isolated_cli(tmp_path, "diff", "old.sdsnap", "new.sdsnap", "-o", "out.sddiff"),
        "show": run_isolated_cli(tmp_path, "show", "out.sddiff"),
        "export": run_isolated_cli(tmp_path, "export", "out.sddiff", "--format", "jsonl", "-o", "out.jsonl"),
    }

    assert {name: step.returncode for name, step in steps.items()} == dict.fromkeys(steps, 0), {
        name: step.stderr for name, step in steps.items()
    }
    assert {name: _foreign_lines(step) for name, step in steps.items()} == {name: [] for name in steps}


def _not_a_store(cwd: Path) -> None:
    (cwd / "junk.sdsnap").write_text("not a store\n", encoding="utf-8")
    (cwd / "junk.sddiff").write_text("not a store\n", encoding="utf-8")


_FAILING = {
    "snap": ("snap", "-o", "taken.txt", "--path", "tree"),
    "diff": ("diff", "junk.sdsnap", "junk.sdsnap", "-o", "out.sddiff"),
    "show": ("show", "junk.sddiff"),
    "export": ("export", "junk.sddiff", "--format", "jsonl", "-o", "out.jsonl"),
}


@pytest.mark.os_agnostic
@pytest.mark.parametrize("command", list(_FAILING))
def test_a_failure_writes_exactly_one_error_line(tmp_path: Path, command: str) -> None:
    """The ``... failed`` record is INFO, so it does not repeat the ``Error:`` line as a WARN line."""
    _tree(tmp_path)
    _not_a_store(tmp_path)
    (tmp_path / "taken.txt").write_text("an existing output\n", encoding="utf-8")

    result = run_isolated_cli(tmp_path, *_FAILING[command])

    assert result.returncode == 1, result.stderr
    assert len([line for line in result.stderr.splitlines() if line.startswith("Error: ")]) == 1, result.stderr
    assert _foreign_lines(result) == []


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    ("args", "env"),
    [
        ((), {"LOG_CONSOLE_LEVEL": "INFO"}),
        (("--set", "lib_log_rich.console_level=INFO"), {}),
    ],
    ids=["log-variable", "set-option"],
)
def test_asking_for_info_brings_the_log_lines_back(tmp_path: Path, args: tuple[str, ...], env: dict[str, str]) -> None:
    _tree(tmp_path)

    taken = run_isolated_cli(tmp_path, *args, "snap", "-o", "s.sdsnap", "--path", "tree", env=env)
    refused = run_isolated_cli(tmp_path, *args, "snap", "-o", "s.sdsnap", "--path", "tree", env=env)

    assert taken.returncode == 0, taken.stderr
    assert _TAKING in taken.stderr, taken.stderr
    assert refused.returncode == 1, refused.stderr
    assert _FAILED in refused.stderr, refused.stderr
    assert "[INFO]" in next(line for line in refused.stderr.splitlines() if _FAILED in line)


_SHOWING = "Showing a store"


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    ("args", "env"),
    [
        ((), {"LOG_CONSOLE_LEVEL": "bogus"}),
        (("--set", "lib_log_rich.console_level=bogus"), {}),
    ],
    ids=["log-variable", "section"],
)
def test_a_refused_logging_setting_keeps_the_bundled_level(
    tmp_path: Path, args: tuple[str, ...], env: dict[str, str]
) -> None:
    """Logging restarted on a refused setting logs at WARNING too, so ``show`` writes no INFO line."""
    _tree(tmp_path)
    taken = run_isolated_cli(tmp_path, "snap", "-o", "s.sdsnap", "--path", "tree")

    shown = run_isolated_cli(tmp_path, *args, "show", "s.sdsnap", env=env)

    assert taken.returncode == 0, taken.stderr
    assert shown.returncode == 0, shown.stderr
    assert _foreign_lines(shown) == []


@pytest.mark.os_agnostic
def test_a_valid_log_variable_still_applies_when_the_section_is_refused(tmp_path: Path) -> None:
    _tree(tmp_path)
    taken = run_isolated_cli(tmp_path, "snap", "-o", "s.sdsnap", "--path", "tree")

    shown = run_isolated_cli(
        tmp_path, "--set", "lib_log_rich.console_level=bogus", "show", "s.sdsnap", env={"LOG_CONSOLE_LEVEL": "INFO"}
    )

    assert taken.returncode == 0, taken.stderr
    assert shown.returncode == 0, shown.stderr
    assert _SHOWING in shown.stderr, shown.stderr
