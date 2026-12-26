r"""The ``procmon`` command, driven through the real CLI on made-up logs and results.

The logs run through the real use case. Where a test needs a result no short log gives, the use case is
replaced by one that writes that result with the store's own writer.
"""

from __future__ import annotations

import csv
import dataclasses
import errno
import io
import itertools
import json
import shutil
from contextlib import redirect_stderr
from functools import partial
from typing import TYPE_CHECKING, Any

import pytest
from cli_text import flat, squeezed
from click.testing import CliRunner
from lib_layered_config import Config, ConfigError
from pml_writer import write_csv_log
from procmon_bench import (
    BY_INDEXER,
    OTHER_USER,
    PROCESSES,
    USER,
    Bench,
    DiffFacts,
    Side,
    create,
    delete,
    entry,
    event,
    map_for_writing,
    write,
)
from procmon_result import SAMPLE, Change, act, damage, write_result, written_by
from scratch_env import cache_environ, cache_folder

from sysdelta.adapters import cli as cli_mod
from sysdelta.adapters.cli.procmon_report import echo_report
from sysdelta.adapters.store.scratch import scratch_output
from sysdelta.adapters.store.view import open_procmon_result
from sysdelta.application.models import PROCMON_COLUMNS, EventCounts, Notice, ProcmonResult
from sysdelta.composition import build_testing
from sysdelta.domain.enums import ChangeEffect, DiffCategory, Explained, NoticeCode
from sysdelta.domain.errors import StoreAccessError
from sysdelta.domain.procmon import LogProcess

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping, Sequence
    from pathlib import Path

    from click.testing import Result

    from sysdelta.application.models import ProcmonRequest
    from sysdelta.application.ports import ExplainChanges, Progress
    from sysdelta.composition import AppServices

COUNTS = EventCounts(
    read=12, changing=9, outside_time=1, outside_roots=2, without_user=3, write_back=4, damaged=5, unknown=6
)
#: What the report says of the made-up programs the first time it names them.
APP_IS = [r"    image path: C:\work\app.exe", r"    user: PC-ONE\user", r'    command line: "C:\work\app.exe" --run']
INDEXER_IS = [
    r"    image path: C:\tools\indexer.exe",
    r"    user: NT AUTHORITY\SYSTEM",
    "    command line: indexer.exe --key hunter2",
]
TIMES = "00:15:00 .. 00:16:40 UTC"


class Command:
    """The command with its cache folder below the folder of the test."""

    def __init__(self, folder: Path) -> None:
        self.bench = Bench(folder)
        self.home = folder / "home"
        self.home.mkdir()

    def run(self, *args: str | Path, **services: Any) -> Result:
        return self.invoke("procmon", *args, **services)

    def invoke(self, *args: str | Path, **services: Any) -> Result:
        return CliRunner().invoke(cli_mod.cli, [str(arg) for arg in args], obj=partial(self._services, services))

    def errors_at(self, stderr: io.StringIO, *args: str | Path, **services: Any) -> list[str]:
        """The lines a successful run writes to *stderr*, whatever kind of stream that is."""
        words = ["procmon", *(str(arg) for arg in args)]
        with redirect_stderr(stderr):
            code = cli_mod.cli.main(words, obj=partial(self._services, services), standalone_mode=False)
        assert not code, stderr.getvalue()
        return stderr.getvalue().splitlines()

    def _services(self, instead: Mapping[str, Any]) -> AppServices:
        scratch = partial(scratch_output, environ=cache_environ(self.home))
        return dataclasses.replace(build_testing(), **{"scratch_output": scratch, **instead})

    @property
    def left_behind(self) -> list[Path]:
        """What lies below the user's folder, the cache folder itself left out."""
        return [path for path in self.home.rglob("*") if not cache_folder(self.home).is_relative_to(path)]


@pytest.fixture
def command(tmp_path: Path) -> Command:
    return Command(tmp_path)


@pytest.fixture
def diff(command: Command) -> Path:
    """``a.txt`` and ``b.txt`` modified, ``gone.txt`` deleted, ``new.txt`` added, ``cache/c.txt`` volatile."""
    old = [entry("a.txt"), entry("b.txt"), entry("gone.txt")]
    new = [entry("a.txt", "b", changed_at=2), entry("b.txt", "b", changed_at=2), entry("new.txt")]
    return command.bench.diff(Side(files=old), Side(files=new))


def _events() -> list[Any]:
    """``app.exe`` changes and makes, ``indexer.exe`` only reads what nobody is seen to change."""
    work = "C:\\work\\"
    return [
        write(f"{work}a.txt"),
        write(f"{work}a.txt"),
        delete(f"{work}gone.txt"),
        create(f"{work}new.txt"),
        event("ReadFile", f"{work}b.txt", by=BY_INDEXER),
    ]


def _instead(
    changes: Sequence[Change] = SAMPLE,
    processes: Mapping[int, LogProcess] | None = None,
    *,
    user_sid: str | None = USER,
    notices: tuple[Notice, ...] = (),
) -> ExplainChanges:
    """A use case that finds *changes* whatever the log holds."""

    def explain(request: ProcmonRequest, *, progress: Progress | None = None) -> ProcmonResult:
        if progress is not None:
            progress(12)
        beside = request.diff.parent / "made" / "r.sdproc"
        beside.parent.mkdir(exist_ok=True)
        beside.unlink(missing_ok=True)
        write_result(beside, changes, *(() if processes is None else (processes,)))
        shutil.move(beside, request.output)
        tally: dict[tuple[DiffCategory, bool, bool, Explained], int] = {}
        for change in changes:
            key = (change.category, change.noise, change.volatile, change.explained)
            tally[key] = tally.get(key, 0) + 1
        return ProcmonResult(
            output=request.output,
            changes=len(changes),
            causes=0,
            user_sid=user_sid,
            events=COUNTS,
            tally=tally,
            notices=notices,
        )

    return explain


def _data(result: Result) -> dict[str, Any]:
    assert result.exit_code == 0, result.output
    document = json.loads(result.stdout)
    assert (document["ok"], document["command"]) == (True, "procmon")
    return document["data"]


# --- the report ---


@pytest.mark.os_agnostic
def test_the_report(command: Command, diff: Path) -> None:
    log = command.bench.log(_events())

    result = command.run(diff, log)

    assert result.exit_code == 0, result.output
    assert result.stdout.splitlines() == [
        r"modified C:\work\a.txt",
        "  app.exe (100) WriteFile x2 00:15:00 .. 00:15:00 UTC",
        *APP_IS,
        r"deleted C:\work\gone.txt",
        "  app.exe (100) SetDispositionInformationFile x1 00:15:00 .. 00:15:00 UTC",
        r"added C:\work\new.txt",
        "  app.exe (100) CreateFile x1 00:15:00 .. 00:15:00 UTC",
        "",
        "Not explained:",
        r"modified C:\work\b.txt <- not explained",
        "",
        "Programs:",
        "  app.exe (100) changes 3, events 4",
        "",
        "Changes:",
        "  added        yes 1, possible 0, no 0",
        "  deleted      yes 1, possible 0, no 0",
        "  modified     yes 1, possible 0, no 1",
        "  silent       yes 0, possible 0, no 0",
        "  metadata     yes 0, possible 0, no 0",
        "  type_changed yes 0, possible 0, no 0",
        "  self         yes 0, possible 0, no 0",
        "hidden: self 0, noise 0, volatile 0",
        "events: read 5, changing 4, outside time 0, outside roots 0, without user 0, "
        "write-back 0, damaged 0, unknown 0",
        "user: not known",
    ]


@pytest.mark.os_agnostic
def test_the_report_of_a_change_of_every_sort(command: Command, diff: Path) -> None:
    result = command.run(diff, command.bench.log([]), explain_changes=_instead())

    assert result.exit_code == 0, result.output
    lines = result.stdout.splitlines()
    assert lines[: lines.index("Changes:")] == [
        r"modified C:\work\a.txt",
        f"  app.exe (100) WriteFile x3 {TIMES}",
        *APP_IS,
        rf"  indexer.exe (200) SetBasicInformationFile x1 {TIMES} earlier via C:\old -> C:\work",
        *INDEXER_IS,
        r"silent HKU\.DEFAULT\App (Default)",
        f"  app.exe (100) RegSetValue x1 {TIMES}",
        "",
        "Not explained:",
        r"modified C:\work\b.txt <- not explained",
        r"deleted C:\work\d.txt <- not explained; seen: indexer.exe (200) ReadFile x2 [read]",
        "",
        "Programs:",
        "  app.exe (100) changes 2, events 4",
        "  indexer.exe (200) changes 1, events 1",
        "",
    ]
    assert lines[-3:] == [
        "hidden: self 1, noise 1, volatile 1",
        "events: read 12, changing 9, outside time 1, outside roots 2, without user 3, "
        "write-back 4, damaged 5, unknown 6",
        f"user: {USER}",
    ]


@pytest.mark.os_agnostic
def test_hidden_changes_are_reported_only_when_asked_for(command: Command, diff: Path) -> None:
    log = command.bench.log([])
    names = ("noisy.txt", "c.txt", "before.sdsnap")

    plain = command.run(diff, log, explain_changes=_instead())
    volatile = command.run(diff, log, "--include", "volatile", explain_changes=_instead())
    every = command.run(diff, log, "--include", "all", explain_changes=_instead())
    as_json = _data(command.run(diff, log, "--include", "volatile", "--json", explain_changes=_instead()))

    assert [[name in result.stdout for name in names] for result in (plain, volatile, every)] == [
        [False, False, False],
        [False, True, False],
        [True, True, True],
    ]
    assert "  app.exe (100) changes 2, events 4" in plain.stdout.splitlines()
    assert "  app.exe (100) changes 3, events 5" in volatile.stdout.splitlines()
    assert [any(row["path"].endswith(name) for row in as_json["rows"]) for name in names] == [False, True, False]


@pytest.mark.os_agnostic
def test_a_warning_of_the_run_is_reported(command: Command, diff: Path) -> None:
    """``explain_changes`` warns of a log that does not fit the diff; the text can come from the log."""
    notice = Notice(code=NoticeCode.LOG_OTHER_HOST, message="the log is of PC-TWO\x1b[2J")
    log = command.bench.log([])

    text = command.run(diff, log, explain_changes=_instead(notices=(notice,)))
    as_json = command.run(diff, log, "--json", explain_changes=_instead(notices=(notice,)))

    assert "Warning: the log is of PC-TWO\\x1b[2J" in text.stderr.splitlines()
    assert json.loads(as_json.stdout)["warnings"] == [{"code": notice.code.value, "message": notice.message}]


@pytest.mark.os_agnostic
def test_a_root_the_log_never_names_is_reported_without_raw_control_characters(command: Command) -> None:
    old, new = (Side(files=[entry("a.txt", digest)]) for digest in ("a", "b"))
    root = "C:\\work\x1b[2J"
    diff = command.bench.diff(old, new, DiffFacts(os_path=root))
    log = command.bench.log([write("C:\\work\\a.txt")])

    text = command.run(diff, log)
    [warning] = json.loads(command.run(diff, log, "--json").stdout)["warnings"]

    assert "Warning: no event of the log lies in C:\\work\\x1b[2J where" in text.stderr
    assert "\x1b" not in text.output
    assert (warning["code"], root in warning["message"]) == ("log_root_unseen", True)


@pytest.mark.os_agnostic
def test_a_report_without_changes_says_none(command: Command, diff: Path) -> None:
    result = command.run(diff, command.bench.log([]), explain_changes=_instead([]))

    assert result.stdout.splitlines()[:7] == ["none", "", "Not explained:", "none", "", "Programs:", "  none"]


@pytest.mark.os_agnostic
def test_a_possible_cause_is_marked_and_counted_apart(command: Command, diff: Path) -> None:
    log = command.bench.log([map_for_writing("C:\\work\\a.txt")])

    result = command.run(diff, log)

    lines = result.stdout.splitlines()
    assert lines[0] == r"modified C:\work\a.txt (possible)"
    assert "  modified     yes 0, possible 1, no 1" in lines


@pytest.mark.os_agnostic
def test_a_read_is_never_shown_as_what_made_the_change(command: Command, diff: Path) -> None:
    log = command.bench.log(_events())
    seen = r"modified C:\work\b.txt <- not explained; seen: indexer.exe (200) ReadFile x1 [read]"
    output = command.bench.output

    report = command.run(diff, log, "--all-events", "-o", output)
    shown = command.invoke("show", output)

    lines = report.stdout.splitlines()
    assert lines.index("Not explained:") < lines.index(seen) < lines.index("Programs:")
    assert not [line for line in lines[lines.index("Programs:") :] if "indexer.exe" in line]
    assert seen in shown.stdout.splitlines()


@pytest.mark.os_agnostic
def test_reads_and_failed_attempts_at_an_explained_change_are_marked_and_not_counted(
    command: Command, diff: Path
) -> None:
    """``indexer.exe`` only read and failed, so no report may list it as a program that changed something."""
    path = "C:\\work\\a.txt"
    log = command.bench.log(
        [
            write(path),
            event("ReadFile", path),
            event("ReadFile", path, by=BY_INDEXER),
            event("WriteFile", path, by=BY_INDEXER, result="ACCESS DENIED"),
        ]
    )
    output = command.bench.output

    report = command.run(diff, log, "--all-events", "-o", output).stdout.splitlines()
    data = _data(command.run(diff, log, "--all-events", "--json"))
    shown = command.invoke("show", output).stdout

    span = "00:15:00 .. 00:15:00 UTC"
    causes = [line for line in report[: report.index("Not explained:")] if line.startswith("  ") and span in line]
    assert causes == [
        f"  app.exe (100) WriteFile x1 {span}",
        f"  app.exe (100) ReadFile x1 [read] {span}",
        f"  indexer.exe (200) ReadFile x1 [read] {span}",
        f"  indexer.exe (200) WriteFile x1 [failed] {span}",
    ]
    programs = report[report.index("Programs:") + 1 : report.index("Changes:") - 1]
    assert programs == ["  app.exe (100) changes 1, events 1"]
    assert data["processes"] == [{"name": "app.exe", "pid": 100, "changes": 1, "events": 1}]
    assert data["processes_total"] == 1
    effects = [row["effect"] for row in data["rows"] if row["explained"] == "yes"]
    assert effects == ["write", "read", "read", "failed"]
    for marked in ("ReadFile x1 [read]", "WriteFile x1 [failed]"):
        assert f"indexer.exe (200) {marked}" in shown


@pytest.mark.os_agnostic
def test_everything_seen_at_a_change_stands_on_its_one_line(command: Command, diff: Path) -> None:
    read = [act(number, "ReadFile", ChangeEffect.READ) for number in (1, 2)]
    change = Change(number=1, path="C:\\work\\x", explained=Explained.NO, acts=read)

    result = command.run(diff, command.bench.log([]), explain_changes=_instead([change]))

    line = result.stdout.splitlines()[3]
    assert line == (
        r"modified C:\work\x <- not explained; "
        "seen: app.exe (100) ReadFile x1 [read], indexer.exe (200) ReadFile x1 [read]"
    )


@pytest.mark.os_agnostic
def test_programs_and_changes_that_read_the_same_stay_apart(command: Command, diff: Path) -> None:
    """Two programs of one name whose ids the log does not hold, and two changes with one text."""
    twins = {number: LogProcess(name="app.exe", pid=None) for number in (1, 2)}
    changes = [Change(number=1, path="C:\\work\\x", acts=[written_by(1), written_by(2)])]
    changes += [Change(number=number, path="C:\\work\\y", acts=[written_by(2)]) for number in (2, 3)]
    changes += [Change(number=number, path="C:\\work\\z", explained=Explained.NO) for number in (4, 5)]

    result = command.run(diff, command.bench.log([]), explain_changes=_instead(changes, twins))

    lines = result.stdout.splitlines()
    did = f"  app.exe WriteFile x1 {TIMES}"
    assert lines[: lines.index("Changes:")] == [
        *[r"modified C:\work\x", did, did],
        *[r"modified C:\work\y", did] * 2,
        "",
        "Not explained:",
        *[r"modified C:\work\z <- not explained"] * 2,
        "",
        "Programs:",
        "  app.exe changes 3, events 3",
        "  app.exe changes 1, events 1",
        "",
    ]


@pytest.mark.os_agnostic
def test_a_program_is_described_again_when_too_many_were_named(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """With room for two programs: 1 and 2 are remembered, 3 empties the list, so 1 is described again."""
    programs = {number: LogProcess(name=f"p{number}", pid=number, image_path=f"I{number}") for number in (1, 2, 3)}
    order = (1, 2, 1, 3, 1, 3)
    changes = [Change(number=n, path=f"C:\\work\\{n}", acts=[written_by(p)]) for n, p in enumerate(order, 1)]
    result = _instead(changes, programs)
    made = result(Bench(tmp_path).request(tmp_path / "d.sddiff", tmp_path / "log.pml"))
    view = open_procmon_result(made.output)
    try:
        echo_report(view, made, include=frozenset(), remembered=2)
    finally:
        view.close()

    described = [line.strip() for line in capsys.readouterr().out.splitlines() if "image path" in line]
    assert described == [f"image path: I{number}" for number in (1, 2, 3, 1)]


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    ("stored", "shown"),
    [
        ("2026-01-01T10:03:01.1234567Z", "10:03:01 .. 10:03:01 UTC"),
        ("10:03:01,1234567", "10:03:01,1234567 .. 10:03:01,1234567"),
        ("1/1/2026 10:03:01 AM", "1/1/2026 10:03:01 AM .. 1/1/2026 10:03:01 AM"),
        ("2026-01-01T10:03:01 \x1b[2J", r"2026-01-01T10:03:01 \x1b[2J .. 2026-01-01T10:03:01 \x1b[2J"),
        ("", "? .. ?"),
    ],
)
def test_the_time_of_a_cause(command: Command, diff: Path, stored: str, shown: str) -> None:
    """A PML log has times in UTC, which the report says; a CSV has text in the form of its PC, and no zone."""
    change = Change(number=1, path="C:\\work\\x", acts=[written_by(1, first_time=stored, last_time=stored)])

    result = command.run(diff, command.bench.log([]), explain_changes=_instead([change]))

    assert result.stdout.splitlines()[1] == f"  app.exe (100) WriteFile x1 {shown}"


@pytest.mark.os_agnostic
def test_the_report_of_a_csv_log_has_its_times_as_the_log_words_them(command: Command, diff: Path) -> None:
    columns = "Time of Day", "Process Name", "PID", "Operation", "Path", "Result", "Detail"
    folder = command.bench.folder
    log = write_csv_log(folder / "log.csv", processes=PROCESSES, events=_events()[:1], columns=columns)

    result = command.run(diff, log)

    assert result.stdout.splitlines()[1] == "  app.exe (100) WriteFile x1 12:15:00.0000000 AM .. 12:15:00.0000000 AM"


@pytest.mark.os_agnostic
def test_no_text_of_a_log_reaches_the_terminal_raw(command: Command, diff: Path) -> None:
    """Whoever ran a program chose its name and command line, and could have them clear the screen."""
    bad = "\x1b[2J\n"
    shown = r"\x1b[2J\x0a"
    hostile = LogProcess(name=f"n{bad}", pid=7, image_path=f"i{bad}", user=f"u{bad}", command_line=f"c{bad}")
    done = dataclasses.replace(written_by(1, via=f"v{bad}"), operation=f"o{bad}")
    changes = [
        Change(number=1, path=f"C:\\work\\p{bad}", value_name=f"w{bad}", acts=[done]),
        Change(number=2, path=f"C:\\work\\q{bad}", explained=Explained.NO, acts=[done]),
    ]

    result = command.run(
        diff, command.bench.log([]), explain_changes=_instead(changes, {1: hostile}, user_sid=f"S{bad}")
    )

    lines = result.stdout.splitlines()
    # CliRunner takes colour codes out of what it captures, so the escaped form is asked for as well.
    assert "\x1b" not in result.stdout
    assert lines[:5] == [
        rf"modified C:\work\p{shown} w{shown}",
        f"  n{shown} (7) o{shown} x1 {TIMES} via v{shown}",
        f"    image path: i{shown}",
        f"    user: u{shown}",
        f"    command line: c{shown}",
    ]
    assert lines[7] == (
        rf"modified C:\work\q{shown} <- not explained; seen: n{shown} (7) o{shown} x1 [write] via v{shown}"
    )
    assert f"  n{shown} (7) changes 1, events 1" in lines
    assert lines[-1] == f"user: S{shown}"


# --- where the result goes ---


@pytest.mark.os_agnostic
def test_a_result_is_written_and_read_by_show_and_export(command: Command, diff: Path, tmp_path: Path) -> None:
    log = command.bench.log(_events())
    before = diff.read_bytes()
    output = tmp_path / "result.sdproc"

    without = command.run(diff, log)
    result = command.run(diff, log, "-o", output)
    shown = command.invoke("show", output, "--json")
    exported = command.invoke("export", output, "--format", "csv", "-o", tmp_path / "out.csv")

    assert result.exit_code == 0, result.output
    assert result.stdout.splitlines() == [*without.stdout.splitlines(), f"Result written: {output}"]
    as_json = _data(command.run(diff, log, "--json"))
    assert json.loads(shown.stdout)["data"]["rows"] == as_json["rows"]
    assert exported.exit_code == 0, exported.output
    with (tmp_path / "out.csv").open(encoding="utf-8", newline="") as handle:
        assert [row["process"] for row in csv.DictReader(handle)] == ["app.exe", "", "app.exe", "app.exe"]
    assert diff.read_bytes() == before
    assert command.left_behind == []


@pytest.mark.os_agnostic
def test_an_existing_result_is_replaced_only_with_force(command: Command, diff: Path) -> None:
    log = command.bench.log(_events())
    output = command.bench.output
    output.write_bytes(b"mine")

    refused = command.run(diff, log, "-o", output)
    kept = output.read_bytes()
    forced = command.run(diff, log, "-o", output, "--force")

    assert (refused.exit_code, kept, forced.exit_code) == (1, b"mine", 0)
    assert "--force" in refused.stderr
    assert output.read_bytes() != b"mine"


def _broken(request: ProcmonRequest, *, progress: Progress | None = None) -> ProcmonResult:
    """A run that fails with its working files written."""
    request.output.write_bytes(b"result")
    request.output.with_name(f"{request.output.name}.0123456789abcdef.partial").write_bytes(b"half")
    raise StoreAccessError(f"{request.diff}: the disk is full")


def _interrupted(request: ProcmonRequest, *, progress: Progress | None = None) -> ProcmonResult:
    request.output.write_bytes(b"result")
    raise KeyboardInterrupt


@pytest.mark.os_agnostic
@pytest.mark.parametrize(("explain", "code"), [(None, 0), (_broken, 1), (_interrupted, 1)])
@pytest.mark.parametrize("options", [[], ["--json"]])
def test_without_an_output_nothing_stays(
    command: Command, diff: Path, explain: ExplainChanges | None, code: int, options: list[str]
) -> None:
    services = {} if explain is None else {"explain_changes": explain}

    result = command.run(diff, command.bench.log(_events()), *options, **services)

    assert result.exit_code == code, result.output
    assert cache_folder(command.home).is_dir()
    assert command.left_behind == []


@pytest.mark.os_agnostic
@pytest.mark.parametrize("failure", [StoreAccessError("the disk is gone"), KeyboardInterrupt()])
def test_a_report_that_breaks_off_leaves_nothing(command: Command, diff: Path, failure: BaseException) -> None:
    class Breaking:
        """A result whose second reading fails, when the first part of the report is printed."""

        def __init__(self, path: Path) -> None:
            self._view = open_procmon_result(path)
            self.readings = 0

        def causes(self, query: Any) -> Iterator[Any]:
            self.readings += 1
            if self.readings == 2:
                raise failure
            return self._view.causes(query)

        def __getattr__(self, name: str) -> Any:
            return getattr(self._view, name)

    result = command.run(diff, command.bench.log(_events()), open_procmon_result=Breaking)

    assert result.exit_code == 1
    assert result.stdout.startswith("modified ")
    assert command.left_behind == []


@pytest.mark.os_agnostic
def test_the_working_files_lie_in_the_folder_of_the_result(command: Command, diff: Path) -> None:
    """The names of a log go through a working store on disk; the temp folder is never used for it."""
    seen: list[list[str]] = []

    def watching(request: ProcmonRequest, *, progress: Progress | None = None) -> ProcmonResult:
        seen.append([request.output.parent.name])
        return build_testing().explain_changes(request, progress=progress)

    result = command.run(diff, command.bench.log(_events()), explain_changes=watching)

    assert result.exit_code == 0, result.output
    assert seen == [["sysdelta"]]


# --- --json ---


@pytest.mark.os_agnostic
def test_the_json_document(command: Command, diff: Path, tmp_path: Path) -> None:
    log = command.bench.log([])
    output = tmp_path / "result.sdproc"

    data = _data(command.run(diff, log, "--json", explain_changes=_instead()))
    with_output = _data(command.run(diff, log, "--json", "-o", output, explain_changes=_instead()))

    assert list(data) == [
        "kind",
        "output",
        "summary",
        "hidden",
        "events",
        "user_sid",
        "processes",
        "processes_total",
        "rows",
    ]
    assert (data["kind"], data["output"], with_output["output"]) == ("procmon", None, str(output))
    assert list(data["summary"]) == [category.value for category in DiffCategory]
    counted = {name: counts for name, counts in data["summary"].items() if any(counts.values())}
    assert counted == {
        "deleted": {"yes": 0, "possible": 0, "no": 1},
        "modified": {"yes": 1, "possible": 0, "no": 1},
        "silent": {"yes": 1, "possible": 0, "no": 0},
    }
    assert data["hidden"] == {"self": 1, "noise": 1, "volatile": 1}
    assert data["events"] == dataclasses.asdict(COUNTS)
    assert data["user_sid"] == USER
    assert data["processes"] == [
        {"name": "app.exe", "pid": 100, "changes": 2, "events": 4},
        {"name": "indexer.exe", "pid": 200, "changes": 1, "events": 1},
    ]
    assert data["processes_total"] == 2
    assert [tuple(row) for row in data["rows"]] == [PROCMON_COLUMNS] * 5
    assert data["rows"] == with_output["rows"]


@pytest.mark.os_agnostic
def test_the_json_document_names_the_1000_programs_with_most_changes(command: Command, diff: Path) -> None:
    """1,002 programs, the last with two changes: it comes first, and the two last of the others are only counted."""
    programs = {number: LogProcess(name="p", pid=number) for number in range(1, 1003)}
    changes = [Change(number=n, path=f"C:\\work\\{n}", acts=[written_by(n)]) for n in programs]
    changes.append(Change(number=1003, path="C:\\work\\1003", acts=[written_by(1002)]))

    data = _data(command.run(diff, command.bench.log([]), "--json", explain_changes=_instead(changes, programs)))

    assert data["processes_total"] == 1002
    assert [program["pid"] for program in data["processes"]] == [1002, *range(1, 1000)]


@pytest.mark.os_agnostic
def test_a_program_in_two_files_of_a_recording_is_counted_once(command: Command, diff: Path) -> None:
    logs = [command.bench.log(_events(), name=name) for name in ("1.pml", "2.pml")]

    one, both = (_data(command.run(diff, *given, "--json")) for given in (logs[:1], logs))

    assert both["processes_total"] == one["processes_total"]
    assert [program["events"] for program in both["processes"]] == [2 * p["events"] for p in one["processes"]]


@pytest.mark.os_agnostic
def test_a_pml_and_a_csv_of_one_recording_give_the_same_rows_but_for_the_times(command: Command, diff: Path) -> None:
    pml = command.bench.log(_events())
    columns = "Time of Day", "Process Name", "PID", "Operation", "Path", "Result", "Detail"
    columns += "User", "Command Line", "Image Path"
    listed = write_csv_log(command.bench.folder / "log.csv", processes=PROCESSES, events=_events(), columns=columns)

    of_pml, of_csv = (_data(command.run(diff, log, "--all-events", "--json"))["rows"] for log in (pml, listed))

    def without_times(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return [{name: value for name, value in row.items() if not name.endswith("_time")} for row in rows]

    assert len(of_pml) == 4
    assert without_times(of_pml) == without_times(of_csv)
    assert of_pml[0]["first_time"] != of_csv[0]["first_time"]


# --- what goes wrong ---


@pytest.mark.os_agnostic
@pytest.mark.parametrize("options", [[], ["--json"]])
def test_a_failed_run_is_reported_and_exits_1(command: Command, diff: Path, options: list[str]) -> None:
    result = command.run(diff, command.bench.log([]), *options, explain_changes=_broken)

    assert result.exit_code == 1
    if options:
        error = json.loads(result.stdout)["error"]
        assert error == {"type": "StoreAccessError", "message": f"{diff}: the disk is full"}
    else:
        assert result.stdout == ""
        assert result.stderr.splitlines()[-1] == f"Error: {diff}: the disk is full"


@pytest.mark.os_agnostic
def test_a_file_that_is_no_diff_or_no_log_exits_1(command: Command, diff: Path, tmp_path: Path) -> None:
    text = tmp_path / "text.pml"
    text.write_text("not a log", encoding="utf-8")
    log = command.bench.log([])

    assert [command.run(*files).exit_code for files in ((diff, text), (log, log))] == [1, 1]


@pytest.mark.os_agnostic
def test_a_cache_folder_that_cannot_be_used_exits_1(command: Command, diff: Path) -> None:
    folder = cache_folder(command.home)
    folder.parent.mkdir(parents=True, exist_ok=True)
    folder.write_bytes(b"mine")

    result = command.run(diff, command.bench.log([]), "--json")

    assert result.exit_code == 1
    assert "-o FILE" in json.loads(result.stdout)["error"]["message"]


@pytest.mark.os_agnostic
@pytest.mark.parametrize("options", [[], ["--json"]])
def test_a_failure_after_the_output_began_goes_to_stderr(command: Command, diff: Path, options: list[str]) -> None:
    """The document on stdout is broken off; a second one after it would be read as part of it."""

    def damaged(request: ProcmonRequest, *, progress: Progress | None = None) -> ProcmonResult:
        result = _instead()(request, progress=progress)
        damage(request.output, "UPDATE causes SET effect = 'nothing' WHERE cause_id = 2")
        return result

    result = command.run(diff, command.bench.log([]), *options, explain_changes=damaged)

    assert result.exit_code == 1
    assert result.stderr.splitlines()[-1].startswith("Error: ")
    assert result.stdout.startswith('{"ok": true' if options else "modified ")
    assert '"ok": false' not in result.stdout


@pytest.mark.os_agnostic
def test_the_usage_errors(command: Command, diff: Path, tmp_path: Path) -> None:
    pml = command.bench.log(_events())
    listed = tmp_path / "log.csv"
    write_csv_log(
        listed,
        processes=PROCESSES,
        events=_events(),
        columns=("Time of Day", "Process Name", "PID", "Operation", "Path"),
    )
    cases: list[tuple[Sequence[str | Path], str]] = [
        ([], "DIFF"),
        ([diff], "LOG"),
        ([diff, pml, "--force"], "--force"),
        ([diff, pml, "-o", ""], "the path is empty"),
        ([tmp_path / "none.sddiff", pml], "is not a file"),
        ([diff, tmp_path / "none.pml"], "is not a file"),
        ([diff, tmp_path], "is not a file"),
        ([diff, pml, "--include", "nothing"], "--include"),
        ([diff, pml, pml], "give each log once"),
        ([diff, pml, listed], "CSV"),
        ([diff, pml, "--user", OTHER_USER], OTHER_USER),
    ]

    for args, named in cases:
        result = command.run(*args, "--json")
        assert result.exit_code == 2, (args, result.output)
        assert squeezed(named) in squeezed(result.stderr), (args, result.stderr)
        assert result.stdout == ""
    assert command.left_behind == []


@pytest.mark.os_agnostic
def test_a_configuration_that_cannot_be_loaded_stops_no_run(command: Command, diff: Path) -> None:
    def get_config(**_kwargs: Any) -> Config:
        raise ConfigError("Invalid TOML in /etc/xdg/app/config.toml")

    result = command.run(diff, command.bench.log(_events()), get_config=get_config)

    assert result.exit_code == 0, result.output


@pytest.mark.os_agnostic
def test_the_help_says_in_which_order_csv_logs_are_read(command: Command) -> None:
    text = flat(command.invoke("procmon", "--help").stdout)

    assert "Several CSV logs are read in the order given, so give them in the order they were recorded" in text


def test_the_help_says_that_the_report_and_the_result_can_hold_passwords(command: Command) -> None:
    text = flat(command.invoke("procmon", "--help").stdout)

    assert "The report and the result hold command lines, which can hold passwords" in text
    assert "a file the report is redirected to" in text
    for option in ("--force", "--all-events", "--user", "--include", "--json", "--output"):
        assert option in text


@pytest.mark.os_agnostic
def test_the_progress_goes_to_the_log(command: Command, diff: Path, caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level("INFO"):
        command.run(diff, command.bench.log([]), explain_changes=_instead())

    assert [record.__dict__["events_read"] for record in caplog.records if "events_read" in record.__dict__] == [12]


class _Terminal(io.StringIO):
    """A stream that says it is a terminal."""

    def isatty(self) -> bool:
        return True


def _in_a_slow_run() -> ExplainChanges:
    """The real use case by a clock that is two seconds later each time it is asked."""
    real: Any = build_testing().explain_changes
    seconds = itertools.count(step=2)
    slow = dataclasses.replace(real.keywords["ports"], clock=lambda: float(next(seconds)))
    return partial(real, ports=slow)


@pytest.mark.os_agnostic
def test_a_terminal_is_told_every_five_seconds_how_many_events_were_read(command: Command, diff: Path) -> None:
    """Asked after each event, the clock says 2, 4, 6 and so on: the first line is due at 5, the next at 11."""
    log = command.bench.log([write("C:\\work\\a.txt")] * 7)

    lines = command.errors_at(_Terminal(), diff, log, explain_changes=_in_a_slow_run())

    assert lines == ["Reading the logs: 3 events read", "Reading the logs: 6 events read"]


@pytest.mark.os_agnostic
@pytest.mark.parametrize(("stream", "options"), [(io.StringIO, []), (_Terminal, ["--json"]), (io.StringIO, ["--json"])])
def test_the_progress_is_shown_on_a_terminal_only_and_not_beside_json(
    command: Command, diff: Path, stream: type[io.StringIO], options: list[str]
) -> None:
    log = command.bench.log([write("C:\\work\\a.txt")] * 7)

    assert command.errors_at(stream(), diff, log, *options, explain_changes=_in_a_slow_run()) == []


class _GoneTerminal(_Terminal):
    """A terminal that was closed after the start: writing to it fails."""

    def write(self, text: str) -> int:
        raise OSError(errno.EIO, "Input/output error")


@pytest.mark.os_agnostic
def test_a_run_goes_on_when_its_terminal_is_gone(command: Command, diff: Path) -> None:
    log = command.bench.log([write("C:\\work\\a.txt")] * 7)

    assert command.errors_at(_GoneTerminal(), diff, log, explain_changes=_in_a_slow_run()) == []
