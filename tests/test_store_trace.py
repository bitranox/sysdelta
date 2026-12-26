r"""The working store of ``sysdelta procmon``: who did what to a file, key or value, whatever it was called then.

Every process of a test has its own number, so the number says which event is meant. The expected lists follow
from the rules in the module docstring of ``trace.py``, not from a run.
"""

from __future__ import annotations

import sqlite3
import sys
from collections import Counter
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from rss_probe import run_and_measure
from trace_log import Found, TraceLog, file, key, value
from trace_model import MODELLED, ModelledFiles

from sysdelta.adapters.store.connection import create_partial
from sysdelta.adapters.store.trace import RANGE_STATEMENTS, STATEMENTS, TRACE_SCHEMA, TraceStore
from sysdelta.application.models import Act, TracedEvent
from sysdelta.domain.enums import ChangeEffect
from sysdelta.domain.errors import StoreAccessError

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from random import Random

    from trace_log import Name

    from sysdelta.application.ports import Trace

    # Static conformance: the adapter satisfies the port it implements.
    _assert_trace: type[Trace] = TraceStore

NOW = False
EARLIER = True


@pytest.fixture
def log(tmp_path: Path) -> Iterator[TraceLog]:
    with TraceStore(create_partial(tmp_path / "trace")) as trace:
        yield TraceLog(trace)


# --- events of one name ---


@pytest.mark.os_agnostic
def test_writes_are_counted_with_the_first_and_the_last_time(log: TraceLog) -> None:
    for _ in range(3):
        log.write(7, file("a"))

    assert log.acts(file("a")) == [
        Act(
            process_id=7,
            operation="Do write",
            effect=ChangeEffect.WRITE,
            events=3,
            first_time="t1",
            last_time="t3",
        )
    ]


@pytest.mark.os_agnostic
def test_acts_come_in_the_order_of_their_first_events(log: TraceLog) -> None:
    log.write(9, file("a"))
    log.write(2, file("a"))
    log.add(2, ChangeEffect.WRITE, file("a"), operation="Another")
    log.write(9, file("a"))

    assert [(act.process_id, act.operation, act.events) for act in log.acts(file("a"))] == [
        (9, "Do write", 2),
        (2, "Do write", 1),
        (2, "Another", 1),
    ]


@pytest.mark.os_agnostic
def test_a_name_without_events_has_no_acts(log: TraceLog) -> None:
    log.write(1, file("a"))

    assert log.found(file("b")) == []


@pytest.mark.os_agnostic
def test_a_deleted_and_recreated_file_keeps_the_acts_of_its_first_life_as_earlier(log: TraceLog) -> None:
    log.write(1, file("a"))
    log.delete(2, file("a"))
    log.create(3, file("a"))
    log.write(4, file("a"))

    assert log.found(file("a")) == [
        Found(1, "write", 1, EARLIER),
        Found(2, "delete", 1, EARLIER),
        Found(3, "create"),
        Found(4, "write"),
    ]


@pytest.mark.os_agnostic
def test_an_event_after_a_deletion_stays_with_the_deleted_file(log: TraceLog) -> None:
    log.delete(1, file("a"))
    log.write(2, file("a"))
    log.add(3, ChangeEffect.READ, file("a"))
    log.add(4, ChangeEffect.FAILED, file("a"))

    assert log.found(file("a")) == [Found(1, "delete"), Found(2, "write"), Found(3, "read"), Found(4, "failed")]


@pytest.mark.os_agnostic
def test_a_read_or_failed_attempt_makes_no_new_life_for_a_deleted_value(log: TraceLog) -> None:
    v = value("K", "v")
    log.write(1, v)
    log.delete(2, v)
    log.add(3, ChangeEffect.READ, v)
    log.add(4, ChangeEffect.FAILED, v)

    assert log.found(v) == [Found(1, "write"), Found(2, "delete"), Found(3, "read"), Found(4, "failed")]


# --- a deletion that is taken back ---


@pytest.mark.os_agnostic
def test_a_file_whose_deletion_is_taken_back_lives_on(log: TraceLog) -> None:
    a, b = file("p\\a"), file("p\\b")
    log.create(1, a)
    log.delete(2, a)
    log.write(1, a)
    log.delete(3, a)
    log.take_back(a)
    log.rename(4, a, b)

    assert log.found(b) == [Found(1, "create"), Found(1, "write"), Found(4, "rename")]
    assert log.found(file("p")) == [Found(1, "child"), Found(4, "child")]


@pytest.mark.os_agnostic
def test_only_the_deletion_taken_back_leaves_the_folder(log: TraceLog) -> None:
    a, b, c = file("p\\a"), file("p\\b"), file("p\\c")
    for name in (a, b, c, a):
        log.delete(1, name)
    log.take_back(a)

    (act,) = log.acts(file("p"))
    assert (act.events, act.first_time, act.last_time) == (2, "t2", "t3")
    assert log.found(b) == [Found(1, "delete")]
    assert log.found(a) == []


@pytest.mark.os_agnostic
def test_a_deletion_on_close_is_not_taken_back(log: TraceLog) -> None:
    a = file("p\\a")
    log.write(1, a)
    log.open_to_delete(2, a)
    log.delete(3, a)
    log.take_back(a)
    log.create(4, a)

    assert log.found(a) == [
        Found(1, "write", earlier=True),
        Found(2, "delete", earlier=True),
        Found(4, "create"),
    ]
    assert log.found(file("p")) == [Found(2, "child"), Found(4, "child")]


@pytest.mark.os_agnostic
def test_a_file_deleted_on_close_does_not_move_with_its_folder(log: TraceLog) -> None:
    log.write(1, file("p\\a"))
    log.open_to_delete(2, file("p\\a"))
    log.delete(3, file("p\\a"))
    log.take_back(file("p\\a"))
    log.rename(4, file("p"), file("q"))

    assert [(one.process, one.effect) for one in log.found(file("q\\a"))] == [(4, "rename")]


@pytest.mark.os_agnostic
def test_deletions_before_and_after_a_question_are_one_act_of_the_folder(log: TraceLog) -> None:
    log.delete(1, file("p\\a"))
    log.delete(1, file("p\\b"))
    assert log.found(file("p")) == [Found(1, "child", 2)]
    log.delete(1, file("p\\0"))

    (act,) = log.acts(file("p"))
    assert (act.events, act.first_time, act.last_time) == (3, "t1", "t3")


@pytest.mark.os_agnostic
def test_nothing_is_taken_back_for_a_name_that_was_not_deleted(log: TraceLog) -> None:
    a, b, new = file("a"), file("b"), file("new")
    log.take_back(new)
    log.write(1, a)
    log.take_back(a)
    log.write(2, new)
    log.rename(2, new, a)
    log.take_back(b)

    assert log.found(a) == [Found(1, "write", earlier=True), Found(2, "write"), Found(2, "rename")]
    assert log.found(b) == []


@pytest.mark.os_agnostic
def test_a_deletion_is_taken_back_through_the_old_name_of_the_folder(log: TraceLog) -> None:
    log.write(1, file("p\\a"))
    log.rename(2, file("p"), file("q"))
    log.delete(3, file("q\\a"))
    log.take_back(file("p\\a"))
    log.rename(4, file("q\\a"), file("q\\b"))

    found = log.found(file("q\\b"))
    assert (Found(1, "write") in found, [one for one in found if one.effect == "delete"]) == (True, [])


@pytest.mark.os_agnostic
def test_taking_back_does_not_reach_a_file_whose_folder_was_replaced(log: TraceLog) -> None:
    log.delete(1, file("p\\a"))
    log.rename(2, file("q"), file("p"))
    log.take_back(file("p\\a"))

    assert Found(1, "delete", earlier=True) in log.found(file("p\\a"))


@pytest.mark.os_agnostic
def test_a_deletion_shows_that_its_folder_was_there_after_an_older_move(log: TraceLog) -> None:
    log.rename(1, file("x"), file("t"))
    log.delete(2, file("t\\p\\f"))
    log.rename(3, file("x\\p\\f"), file("t"))

    assert Found(2, "child") in log.found(file("t\\p"))


# --- renames ---


@pytest.mark.os_agnostic
def test_a_file_saved_through_a_temporary_name_is_explained_by_its_new_content(log: TraceLog) -> None:
    log.write(1, file("a"))
    log.create(2, file("tmp"))
    log.write(3, file("tmp"))
    log.rename(4, file("tmp"), file("a"))

    assert log.found(file("a")) == [
        Found(1, "write", 1, EARLIER),
        Found(2, "create"),
        Found(3, "write"),
        Found(4, "rename"),
    ]
    assert log.found(file("tmp")) == [Found(2, "create"), Found(3, "write"), Found(4, "rename")]


@pytest.mark.os_agnostic
def test_a_chain_of_renames_names_every_program_at_the_last_name(log: TraceLog) -> None:
    log.rename(1, file("a"), file("b"))
    log.rename(2, file("b"), file("c"))
    log.write(3, file("c"))

    assert log.found(file("c")) == [
        Found(1, "rename", via="C:\\a -> C:\\b"),
        Found(2, "rename"),
        Found(3, "write"),
    ]
    assert log.found(file("b")) == [Found(1, "rename"), Found(2, "rename")]
    assert log.found(file("a")) == [Found(1, "rename")]


@pytest.mark.os_agnostic
def test_content_written_before_two_renames_is_found_at_the_last_name(log: TraceLog) -> None:
    log.write(1, file("a"))
    log.rename(2, file("a"), file("b"))
    log.rename(3, file("b"), file("c"))

    assert log.found(file("c")) == [
        Found(1, "write"),
        Found(2, "rename", via="C:\\a -> C:\\b"),
        Found(3, "rename"),
    ]


@pytest.mark.os_agnostic
def test_a_rename_there_and_back_counts_each_act_once(log: TraceLog) -> None:
    log.write(1, file("a"))
    log.rename(2, file("a"), file("b"))
    log.rename(3, file("b"), file("a"))

    assert log.found(file("a")) == [
        Found(1, "write"),
        Found(2, "rename", via="C:\\a -> C:\\b"),
        Found(3, "rename"),
    ]


@pytest.mark.os_agnostic
def test_a_write_under_the_old_name_counts_for_the_new_one(log: TraceLog) -> None:
    log.rename(1, file("a"), file("b"))
    log.write(2, file("a"))

    assert log.found(file("b")) == [Found(1, "rename"), Found(2, "write")]
    assert log.found(file("a")) == [Found(1, "rename")]


@pytest.mark.os_agnostic
def test_a_write_under_the_old_name_of_the_folder_counts_for_the_new_one(log: TraceLog) -> None:
    log.rename(1, file("d"), file("e"))
    log.write(2, file("d\\f"))

    assert log.found(file("e\\f")) == [Found(1, "rename", via="C:\\d -> C:\\e"), Found(2, "write")]
    assert log.found(file("d\\f")) == [Found(1, "rename", via="C:\\d -> C:\\e")]


@pytest.mark.os_agnostic
def test_a_write_under_an_old_name_follows_two_renames(log: TraceLog) -> None:
    log.rename(1, file("a"), file("d\\b"))
    log.rename(2, file("d"), file("e"))
    log.write(3, file("a"))

    assert Found(3, "write") in log.found(file("e\\b"))


@pytest.mark.os_agnostic
def test_a_write_through_the_old_folder_follows_a_file_renamed_after_it(log: TraceLog) -> None:
    log.rename(1, file("d"), file("e"))
    log.rename(2, file("e\\f"), file("e\\g"))
    log.write(3, file("d\\f"))

    assert log.found(file("e\\g")) == [
        Found(1, "rename", via="C:\\d -> C:\\e"),
        Found(2, "rename"),
        Found(3, "write"),
    ]


@pytest.mark.os_agnostic
def test_a_rename_through_the_old_folder_follows_a_file_renamed_after_it(log: TraceLog) -> None:
    log.rename(1, file("a"), file("b"))
    log.rename(2, file("b\\f"), file("b\\g"))
    log.write(4, file("a\\f"))
    log.rename(5, file("a\\f"), file("h"))

    assert Found(4, "write") in log.found(file("h"))
    assert Found(5, "rename") in log.found(file("h"))


@pytest.mark.os_agnostic
def test_a_deletion_through_the_old_folder_ends_the_file_renamed_after_it(log: TraceLog) -> None:
    log.rename(1, file("d"), file("e"))
    log.rename(2, file("e\\f"), file("e\\g"))
    log.delete(3, file("d\\f"))

    assert Found(3, "delete") in log.found(file("e\\g"))


@pytest.mark.os_agnostic
@pytest.mark.parametrize("stale", ["e\\f", "e\\g"])
def test_after_a_rename_there_and_back_every_stale_name_leads_home(log: TraceLog, stale: str) -> None:
    log.rename(1, file("d"), file("e"))
    log.rename(1, file("e\\f"), file("e\\g"))
    log.rename(1, file("e\\g"), file("e\\f"))
    log.rename(1, file("e"), file("d"))
    log.write(3, file(stale))

    assert Found(3, "write") in log.found(file("d\\f"))


@pytest.mark.os_agnostic
def test_a_file_in_a_folder_made_anew_does_not_follow_the_old_folder(log: TraceLog) -> None:
    log.rename(1, file("d"), file("e"))
    log.rename(2, file("e\\f"), file("e\\g"))
    log.create(4, file("d"))
    log.write(3, file("d\\f"))

    assert Found(3, "write") in log.found(file("d\\f"))
    assert Found(3, "write") not in log.found(file("e\\g"))


@pytest.mark.os_agnostic
def test_a_write_through_the_old_folder_does_not_go_to_a_file_made_there_since(log: TraceLog) -> None:
    log.rename(1, file("d"), file("e"))
    log.rename(2, file("e\\f"), file("e\\g"))
    log.create(4, file("e\\f"))
    log.write(3, file("d\\f"))

    assert log.found(file("e\\f"))[-1] == Found(4, "create")
    assert Found(3, "write") in log.found(file("e\\g"))


@pytest.mark.os_agnostic
@pytest.mark.parametrize("made_again", [False, True])
def test_a_write_through_the_old_folder_follows_a_renamed_file_when_the_folder_moves_on(
    log: TraceLog, made_again: bool
) -> None:
    log.rename(1, file("d"), file("e"))
    log.rename(2, file("e\\f"), file("e\\g"))
    log.rename(4, file("e"), file("i"))
    if made_again:
        log.create(4, file("i\\f"))
    log.write(3, file("d\\f"))

    assert Found(3, "write") in log.found(file("i\\g"))
    assert Found(3, "write") not in log.found(file("i\\f"))


@pytest.mark.os_agnostic
def test_a_name_given_through_the_old_folder_is_no_old_name_any_more(log: TraceLog) -> None:
    log.rename(1, file("d"), file("e"))
    log.rename(1, file("e\\y"), file("e\\z"))
    log.rename(2, file("d\\x"), file("d\\y"))
    log.write(3, file("d\\y"))

    assert Found(3, "write") in log.found(file("e\\y"))
    assert Found(3, "write") not in log.found(file("e\\z"))


@pytest.mark.os_agnostic
def test_a_folder_made_anew_ends_the_old_names_below_it(log: TraceLog) -> None:
    log.rename(1, file("d\\f"), file("g"))
    log.create(2, file("d"))
    log.write(3, file("d\\f\\x"))

    assert Found(3, "write") in log.found(file("d\\f\\x"))
    assert Found(3, "write") not in log.found(file("g\\x"))


@pytest.mark.os_agnostic
@pytest.mark.parametrize(("folder", "kept"), [("n000", True), ("n099", True), ("n100", False)])
def test_a_rename_adds_a_hundred_older_spellings_of_the_old_name(log: TraceLog, folder: str, kept: bool) -> None:
    """The folder had 101 older names. The file made at the old name shows where the last one of them leads."""
    for number in range(101):
        log.rename(1, file(f"n{number:03}"), file(f"n{number + 1:03}"))
    log.rename(2, file("n101\\f"), file("n101\\g"))
    log.create(4, file("n101\\f"))
    log.write(3, file(f"{folder}\\f"))

    assert (Found(3, "write") in log.found(file("n101\\g"))) is kept
    assert (Found(3, "write") in log.found(file("n101\\f"))) is not kept


@pytest.mark.os_agnostic
def test_the_spellings_with_the_fewest_replaced_names_are_added_first(log: TraceLog) -> None:
    """``y\\r`` replaces one name, like the 99 older names of ``y``; each of those followed by ``\\r`` replaces two."""
    for number in range(98):
        log.rename(1, file(f"n{number:03}"), file(f"n{number + 1:03}"))
    log.rename(1, file("n098"), file("y"))
    log.rename(1, file("y\\r"), file("y\\s"))
    log.rename(2, file("y\\s\\f"), file("y\\s\\g"))
    log.create(4, file("y\\s\\f"))
    log.write(3, file("y\\r\\f"))

    assert Found(3, "write") in log.found(file("y\\s\\g"))


@pytest.mark.os_agnostic
def test_a_folder_with_more_than_a_hundred_older_names_gives_those_with_the_fewest_replaced_first(
    log: TraceLog,
) -> None:
    """``y\\s`` has 122: ``y\\r`` and ``y\\t`` replace one name, and 120 that come before them by name replace two."""
    for number in range(60):
        log.rename(1, file(f"n{number:03}"), file("y" if number == 59 else f"n{number + 1:03}"))
    log.rename(1, file("y\\r"), file("y\\t"))
    log.rename(1, file("y\\t"), file("y\\s"))
    log.rename(2, file("y\\s\\f"), file("y\\s\\g"))
    log.create(4, file("y\\s\\f"))
    log.write(3, file("y\\r\\f"))

    assert Found(3, "write") in log.found(file("y\\s\\g"))
    assert Found(3, "write") not in log.found(file("y\\s\\f"))


@pytest.mark.os_agnostic
@pytest.mark.parametrize(("depth", "reached"), [(100, True), (101, False)])
def test_old_names_are_replaced_a_bounded_number_of_times(log: TraceLog, depth: int, reached: bool) -> None:
    """The hundred older names of ``top`` leave no room for other spellings, so each step replaces one key."""
    for number in range(100):
        log.rename(1, key(f"n{number:03}"), key("top" if number == 99 else f"n{number + 1:03}"))
    now = ["top"]
    for level in range(depth):
        log.rename(1, key("\\".join([*now, f"old{level}"])), key("\\".join([*now, f"new{level}"])))
        now.append(f"new{level}")
    log.write(3, value("\\".join(["top", *(f"old{level}" for level in range(depth))]), "v"))

    assert (Found(3, "write") in log.found(value("\\".join(now), "v"))) is reached


@pytest.mark.os_agnostic
def test_the_longest_old_name_decides_where_an_event_belongs(log: TraceLog) -> None:
    log.rename(1, file("d\\f"), file("g"))
    log.rename(2, file("d"), file("e"))
    log.write(3, file("d\\f"))

    assert log.found(file("g")) == [Found(1, "rename"), Found(3, "write")]


@pytest.mark.os_agnostic
def test_once_the_old_name_is_made_again_its_events_are_its_own(log: TraceLog) -> None:
    log.rename(1, file("a"), file("b"))
    log.create(2, file("a"))
    log.write(3, file("a"))

    assert log.found(file("a")) == [Found(1, "rename", 1, EARLIER), Found(2, "create"), Found(3, "write")]
    assert log.found(file("b")) == [Found(1, "rename")]


@pytest.mark.os_agnostic
def test_once_a_file_is_made_in_the_old_folder_the_folder_is_there_again(log: TraceLog) -> None:
    log.rename(1, file("d"), file("e"))
    log.create(2, file("d\\new"))
    log.write(3, file("d\\f"))

    assert Found(3, "write") in log.found(file("d\\f"))
    assert log.found(file("e\\f")) == [Found(1, "rename", via="C:\\d -> C:\\e")]


@pytest.mark.os_agnostic
def test_a_folder_rename_explains_a_file_without_events_on_both_sides(log: TraceLog) -> None:
    log.rename(1, file("d"), file("e"))

    moved = [Found(1, "rename", via="C:\\d -> C:\\e")]
    assert log.found(file("d\\sub\\f")) == moved
    assert log.found(file("e\\sub\\f")) == moved


@pytest.mark.os_agnostic
def test_a_file_written_before_its_folder_moved_keeps_its_writer(log: TraceLog) -> None:
    log.write(1, file("d\\sub\\f"))
    log.rename(2, file("d"), file("e"))

    assert log.found(file("e\\sub\\f")) == [Found(1, "write"), Found(2, "rename", via="C:\\d -> C:\\e")]


@pytest.mark.os_agnostic
def test_a_file_first_seen_after_its_folder_moved_was_moved_with_it(log: TraceLog) -> None:
    log.rename(1, file("folder"), file("folder2"))
    log.write(2, file("folder2\\sub\\b.txt"))

    assert log.found(file("folder2\\sub\\b.txt")) == [
        Found(1, "rename", via="C:\\folder -> C:\\folder2"),
        Found(2, "write"),
    ]


@pytest.mark.os_agnostic
def test_a_file_made_in_a_moved_folder_was_not_moved_with_it(log: TraceLog) -> None:
    log.rename(1, file("d"), file("e"))
    log.create(2, file("e\\new"))

    assert log.found(file("e\\new")) == [Found(1, "rename", 1, EARLIER, "C:\\d -> C:\\e"), Found(2, "create")]


@pytest.mark.os_agnostic
def test_the_chain_ends_where_another_file_took_the_name(log: TraceLog) -> None:
    log.rename(1, file("old"), file("a"))
    log.delete(9, file("a"))
    log.create(2, file("a"))
    log.rename(3, file("a"), file("c"))

    assert log.found(file("c")) == [Found(2, "create"), Found(3, "rename")]
    assert log.found(file("a")) == [
        Found(1, "rename", 1, EARLIER),
        Found(9, "delete", 1, EARLIER),
        Found(2, "create"),
        Found(3, "rename"),
    ]


@pytest.mark.os_agnostic
def test_the_chain_ends_where_the_folder_that_moved_was_made_anew(log: TraceLog) -> None:
    log.rename(1, file("x"), file("d"))
    log.create(2, file("d"))
    log.rename(3, file("d"), file("e"))

    assert log.found(file("e\\f")) == [Found(3, "rename", via="C:\\d -> C:\\e")]


@pytest.mark.os_agnostic
def test_a_name_made_anew_after_its_last_move_has_that_move_as_earlier(log: TraceLog) -> None:
    log.rename(1, file("old"), file("a"))
    log.delete(9, file("a"))
    log.create(2, file("a"))

    assert log.found(file("a")) == [
        Found(1, "rename", 1, EARLIER),
        Found(9, "delete", 1, EARLIER),
        Found(2, "create"),
    ]


@pytest.mark.os_agnostic
def test_a_file_whose_folder_was_replaced_has_its_acts_as_earlier(log: TraceLog) -> None:
    log.write(3, file("e\\b"))
    log.rename(3, file("e"), file("i"))
    log.rename(4, file("j"), file("e"))

    assert log.found(file("e\\b")) == [
        Found(3, "write", 1, EARLIER),
        Found(3, "rename", via="C:\\e -> C:\\i"),
        Found(4, "rename", via="C:\\j -> C:\\e"),
    ]


def _replace_folder(log: TraceLog, folder: Callable[[str], Name]) -> None:
    """``e`` moves away and ``j`` comes in its place, with what is in it."""
    log.rename(3, folder("e"), folder("i"))
    log.rename(4, folder("j"), folder("e"))


@pytest.mark.os_agnostic
def test_a_write_in_a_replaced_folder_goes_to_the_file_that_came_with_it(log: TraceLog) -> None:
    log.write(3, file("e\\b"))
    _replace_folder(log, file)
    log.write(5, file("e\\b"))

    assert log.found(file("e\\b")) == [
        Found(3, "write", earlier=True),
        Found(3, "rename", earlier=True, via="C:\\e -> C:\\i"),
        Found(4, "rename", via="C:\\j -> C:\\e"),
        Found(5, "write"),
    ]
    assert Found(5, "write") not in log.found(file("i\\b"))


@pytest.mark.os_agnostic
def test_a_deletion_in_a_replaced_folder_ends_the_file_that_came_with_it(log: TraceLog) -> None:
    log.write(3, file("e\\b"))
    _replace_folder(log, file)
    log.delete(5, file("e\\b"))

    found = log.found(file("e\\b"))
    assert Found(3, "write", earlier=True) in found
    assert Found(5, "delete") in found
    assert Found(3, "write") in log.found(file("i\\b"))


@pytest.mark.os_agnostic
def test_a_rename_in_a_replaced_folder_moves_the_file_that_came_with_it(log: TraceLog) -> None:
    log.write(3, file("e\\b"))
    _replace_folder(log, file)
    log.rename(5, file("e\\b"), file("e\\c"))

    assert log.found(file("e\\c")) == [
        Found(3, "rename", earlier=True, via="C:\\e -> C:\\i"),
        Found(4, "rename", via="C:\\j -> C:\\e"),
        Found(5, "rename"),
    ]
    assert Found(3, "write", earlier=True) in log.found(file("e\\b"))


@pytest.mark.os_agnostic
def test_an_event_in_a_replaced_key_goes_to_the_key_and_value_that_came_with_it(log: TraceLog) -> None:
    log.add(3, ChangeEffect.SECURITY, key("e\\b"))
    log.write(3, value("e\\b", "v"))
    _replace_folder(log, key)
    log.add(5, ChangeEffect.SECURITY, key("e\\b"))
    log.write(5, value("e\\b", "v"))

    of_key, of_value = log.found(key("e\\b")), log.found(value("e\\b", "v"))
    assert {Found(3, "security", earlier=True), Found(5, "security")} <= set(of_key)
    assert {Found(3, "child", earlier=True), Found(5, "child")} <= set(of_key)
    assert {Found(3, "write", earlier=True), Found(5, "write")} <= set(of_value)


@pytest.mark.os_agnostic
def test_a_value_deleted_in_a_replaced_key_is_the_one_that_came_with_it(log: TraceLog) -> None:
    log.write(3, value("e", "v"))
    _replace_folder(log, key)
    log.delete(5, value("e", "v"))

    assert {Found(3, "write", earlier=True), Found(5, "delete")} <= set(log.found(value("e", "v")))


@pytest.mark.os_agnostic
def test_a_file_renamed_there_and_back_before_its_folder_was_replaced_has_its_acts_as_earlier(log: TraceLog) -> None:
    """The last life of ``e\\b`` holds no act, only the rename that began it."""
    log.write(1, file("e\\b"))
    log.rename(2, file("e\\b"), file("e\\x"))
    log.rename(2, file("e\\x"), file("e\\b"))
    _replace_folder(log, file)

    assert Found(1, "write", earlier=True) in log.found(file("e\\b"))
    assert Found(1, "write") in log.found(file("i\\b"))


@pytest.mark.os_agnostic
def test_a_key_moved_to_the_path_of_a_deleted_value_does_not_replace_the_value(log: TraceLog) -> None:
    """A key and a value of one key can have the same name."""
    log.write(3, value("d", "v"))
    log.delete(3, value("d", "v"))
    log.rename(4, key("e"), key("d\\v"))
    log.delete(5, value("d", "v"))

    assert {Found(3, "write"), Found(5, "delete")} <= set(log.found(value("d", "v")))


@pytest.mark.os_agnostic
def test_a_file_that_came_back_with_its_folder_and_left_keeps_its_acts(log: TraceLog) -> None:
    """The last life of ``e\\b`` began with the last move of its folder, so nothing came in its place."""
    log.write(1, file("e\\b"))
    log.rename(2, file("e"), file("x"))
    log.rename(2, file("x"), file("e"))
    log.rename(4, file("e\\b"), file("z"))

    assert Found(1, "write") in log.found(file("e\\b"))


@pytest.mark.os_agnostic
def test_an_event_after_the_deletion_of_a_file_that_came_with_its_folder_stays_with_it(log: TraceLog) -> None:
    log.rename(4, file("j"), file("e"))
    log.delete(5, file("e\\b"))
    log.add(6, ChangeEffect.METADATA, file("e\\b"))

    assert {Found(5, "delete"), Found(6, "metadata")} <= set(log.found(file("e\\b")))


@pytest.mark.os_agnostic
def test_a_file_deleted_after_its_folder_arrived_keeps_its_acts(log: TraceLog) -> None:
    log.rename(1, file("x"), file("e"))
    log.write(2, file("e\\b"))
    log.delete(3, file("e\\b"))

    assert log.found(file("e\\b")) == [
        Found(1, "rename", via="C:\\x -> C:\\e"),
        Found(2, "write"),
        Found(3, "delete"),
    ]


@pytest.mark.os_agnostic
def test_a_value_whose_key_was_replaced_has_its_acts_as_earlier(log: TraceLog) -> None:
    log.write(3, value("K", "v"))
    log.rename(3, key("K"), key("L"))
    log.rename(4, key("J"), key("K"))

    assert Found(3, "write", 1, EARLIER) in log.found(value("K", "v"))
    assert Found(4, "rename", via="HKCU\\J -> HKCU\\K") in log.found(value("K", "v"))


@pytest.mark.os_agnostic
def test_a_key_moved_to_the_name_of_a_deleted_value_leaves_its_acts(log: TraceLog) -> None:
    log.write(2, value("K", "v"))
    log.delete(3, value("K", "v"))
    log.rename(4, key("J"), key("K\\v"))

    assert Found(2, "write") in log.found(value("K", "v"))


@pytest.mark.os_agnostic
def test_a_name_only_seen_after_its_folder_moved_has_that_move_as_current(log: TraceLog) -> None:
    log.rename(1, file("d"), file("e"))
    log.write(2, file("e\\f"))

    assert log.found(file("e\\f")) == [Found(1, "rename", via="C:\\d -> C:\\e"), Found(2, "write")]


@pytest.mark.os_agnostic
def test_a_name_seen_again_after_its_deletion_is_a_new_file_when_it_moves(log: TraceLog) -> None:
    log.write(1, file("b"))
    log.delete(2, file("a"))
    log.write(3, file("a"))
    log.rename(4, file("a"), file("b"))

    assert log.found(file("b")) == [Found(1, "write", 1, EARLIER), Found(4, "rename")]


@pytest.mark.os_agnostic
def test_a_downloaded_file_names_the_downloader_and_the_browser(log: TraceLog) -> None:
    log.create(1, file("x.part"))
    log.write(1, file("x.part"))
    log.rename(2, file("x.part"), file("x.exe"))
    log.add(3, ChangeEffect.METADATA, file("x.exe"))

    assert log.found(file("x.exe")) == [
        Found(1, "create"),
        Found(1, "write"),
        Found(2, "rename"),
        Found(3, "metadata"),
    ]


@pytest.mark.os_agnostic
def test_many_saves_through_one_temporary_name_give_few_acts(log: TraceLog) -> None:
    saves = 5_000
    for _ in range(saves):
        log.create(1, file("tmp"))
        log.write(1, file("tmp"))
        log.rename(1, file("tmp"), file("a"))

    before = saves - 1
    assert log.found(file("a")) == [
        Found(1, "rename", before, EARLIER),
        Found(1, "create"),
        Found(1, "write"),
        Found(1, "rename"),
    ]
    assert log.found(file("tmp")) == [
        Found(1, "create", before, EARLIER),
        Found(1, "write", before, EARLIER),
        Found(1, "rename", before, EARLIER),
        Found(1, "create"),
        Found(1, "write"),
        Found(1, "rename"),
    ]
    renames = [act for act in log.acts(file("a")) if act.effect == ChangeEffect.RENAME]
    assert [(act.first_time, act.last_time) for act in renames] == [("t3", "t14997"), ("t15000", "t15000")]


@pytest.mark.os_agnostic
def test_a_rename_that_changes_only_the_case_moves_nothing(log: TraceLog) -> None:
    log.write(1, file("d\\a"))
    log.rename(2, file("d\\a"), file("d\\A"))
    log.write(3, file("d\\a"))

    assert log.found(file("d\\a")) == [Found(1, "write"), Found(2, "metadata"), Found(3, "write")]
    assert log.found(file("d")) == [Found(2, "child")]


@pytest.mark.os_agnostic
def test_a_longer_name_that_starts_alike_does_not_move(log: TraceLog) -> None:
    log.write(1, file("ab"))
    log.write(2, file("a\\x"))
    log.rename(3, file("a"), file("z"))

    assert log.found(file("ab")) == [Found(1, "write")]
    assert log.found(file("zb")) == []
    assert log.found(file("z\\x")) == [Found(2, "write"), Found(3, "rename", via="C:\\a -> C:\\z")]


@pytest.mark.os_agnostic
def test_a_folder_moved_onto_another_ends_what_was_in_that(log: TraceLog) -> None:
    log.write(1, file("e\\f"))
    log.write(2, file("d\\f"))
    log.rename(3, file("d"), file("e"))
    log.write(4, file("e\\f"))

    assert log.found(file("e\\f")) == [
        Found(1, "write", 1, EARLIER),
        Found(2, "write"),
        Found(3, "rename", via="C:\\d -> C:\\e"),
        Found(4, "write"),
    ]


@pytest.mark.os_agnostic
def test_a_folder_moved_below_itself_ends_without_a_loop(log: TraceLog) -> None:
    """No Windows does this; a damaged or made-up log can say it."""
    log.write(1, file("d\\f"))
    log.rename(2, file("d"), file("d\\sub"))

    assert log.found(file("d\\sub\\f")) == [Found(1, "write"), Found(2, "rename", via="C:\\d -> C:\\d\\sub")]


@pytest.mark.os_agnostic
@pytest.mark.parametrize("named", [file, key])
def test_a_write_after_a_rename_into_itself_stays_at_its_name(log: TraceLog, named: Callable[[str], Name]) -> None:
    """The old name leads nowhere: the new one lies below it, so each replacement would only make a longer name."""
    log.write(1, named("d\\f"))
    log.rename(2, named("d"), named("d\\sub"))
    log.write(3, named("d"))
    log.write(4, named("d\\f"))

    assert Found(3, "write") in log.found(named("d"))
    assert Found(4, "write") in log.found(named("d\\f"))
    # A hundred replacements, the most there are for one event, would end at this name.
    assert Found(3, "write") not in log.found(named("d" + "\\sub" * 100))


@pytest.mark.os_agnostic
def test_a_value_set_after_its_key_was_renamed_into_itself_stays_at_its_name(log: TraceLog) -> None:
    log.rename(2, key("d"), key("d\\sub"))
    log.write(3, value("d", "v"))

    assert Found(3, "write") in log.found(value("d", "v"))


@pytest.mark.os_agnostic
def test_a_write_by_the_old_name_follows_a_rename_to_a_longer_name_that_starts_alike(log: TraceLog) -> None:
    """``dx`` is beside ``d``, not in it."""
    log.rename(2, file("d"), file("dx"))
    log.write(3, file("d\\f"))

    assert Found(3, "write") in log.found(file("dx\\f"))


@pytest.mark.os_agnostic
def test_a_link_below_its_own_file_leaves_the_file_at_its_name(log: TraceLog) -> None:
    log.link(2, file("d"), file("d\\sub"))
    log.write(3, file("d"))

    assert Found(3, "write") in log.found(file("d"))
    assert Found(3, "write") in log.found(file("d\\sub"))


@pytest.mark.os_agnostic
def test_a_folder_renamed_to_its_name_in_capitals_keeps_its_files_and_their_writers(log: TraceLog) -> None:
    log.write(1, file("d\\f"))
    log.rename(2, file("d"), file("D"))
    log.write(3, file("d\\f"))
    log.write(4, file("D\\f"))

    assert log.found(file("d\\f")) == [Found(1, "write"), Found(3, "write"), Found(4, "write")]
    assert Found(2, "metadata") in log.found(file("d"))


@pytest.mark.os_agnostic
@pytest.mark.parametrize("named", [file, key])
def test_two_renames_that_cross_leave_every_write_with_the_one_file(
    log: TraceLog, named: Callable[[str], Name]
) -> None:
    log.write(1, named("a"))
    log.rename(2, named("a"), named("b"))
    log.rename(2, named("b"), named("a"))
    log.write(3, named("a"))
    log.write(4, named("b"))

    assert {Found(1, "write"), Found(3, "write"), Found(4, "write")} <= set(log.found(named("a")))


@pytest.mark.os_agnostic
def test_a_rename_without_a_new_name_is_refused(log: TraceLog) -> None:
    with pytest.raises(ValueError, match="a rename or link needs the new name"):
        log.add(1, ChangeEffect.RENAME, file("a"))


@pytest.mark.os_agnostic
def test_a_rename_through_a_name_given_up_twice_is_taken(log: TraceLog) -> None:
    """``d\\f`` leads to ``e\\f``, which is an old name too and leads to ``e\\g``."""
    log.rename(1, file("d"), file("e"))
    log.rename(2, file("e\\f"), file("e\\g"))
    log.rename(3, file("d\\f"), file("h"))
    log.write(4, file("e\\f"))

    assert log.found(file("h")) == [
        Found(1, "rename", via="C:\\d -> C:\\e"),
        Found(2, "rename", via="C:\\e\\f -> C:\\e\\g"),
        Found(3, "rename"),
        Found(4, "write"),
    ]


@pytest.mark.os_agnostic
def test_a_folder_moved_onto_another_ends_names_it_does_not_bring(log: TraceLog) -> None:
    log.link(1, file("x"), file("e\\f"))
    log.rename(2, file("d"), file("e"))
    log.write(3, file("x"))

    assert Found(3, "write") not in log.found(file("e\\f"))


@pytest.mark.os_agnostic
def test_a_deleted_file_does_not_move_with_its_folder(log: TraceLog) -> None:
    log.write(1, file("d\\f"))
    log.delete(2, file("d\\f"))
    log.rename(3, file("d"), file("e"))

    assert log.found(file("e\\f")) == [Found(3, "rename", via="C:\\d -> C:\\e")]


@pytest.mark.os_agnostic
def test_a_file_renamed_through_the_old_name_of_its_folder_stays_in_the_folder(log: TraceLog) -> None:
    log.rename(1, file("d"), file("e"))
    log.rename(2, file("d\\a"), file("d\\b"))
    log.write(3, file("e\\b"))

    assert log.found(file("e\\b")) == [
        Found(1, "rename", via="C:\\d -> C:\\e"),
        Found(2, "rename"),
        Found(3, "write"),
    ]


# --- hard links ---


@pytest.mark.os_agnostic
def test_a_write_through_either_link_shows_at_both_names(log: TraceLog) -> None:
    log.write(1, file("x"))
    log.link(2, file("x"), file("y"))
    log.write(3, file("y"))
    log.write(4, file("x"))
    all_acts = [Found(1, "write"), Found(2, "link"), Found(3, "write"), Found(4, "write")]

    assert log.found(file("x")) == all_acts
    assert log.found(file("y")) == all_acts


@pytest.mark.os_agnostic
def test_a_link_through_the_old_name_of_its_folder_makes_a_name_given_up_there_a_file_again(log: TraceLog) -> None:
    log.rename(1, file("d"), file("e"))
    log.rename(1, file("e\\b"), file("e\\c"))
    log.link(2, file("d\\a"), file("d\\b"))
    log.write(3, file("e\\b"))

    assert Found(3, "write") in log.found(file("e\\a"))
    assert Found(3, "write") not in log.found(file("e\\c"))


@pytest.mark.os_agnostic
def test_deleting_one_link_does_not_show_at_the_other(log: TraceLog) -> None:
    log.write(1, file("x"))
    log.link(2, file("x"), file("y"))
    log.delete(3, file("y"))

    assert log.found(file("x")) == [Found(1, "write"), Found(2, "link")]
    assert log.found(file("y")) == [Found(3, "delete")]


@pytest.mark.os_agnostic
def test_a_link_onto_an_old_name_makes_that_name_a_file_again(log: TraceLog) -> None:
    log.rename(1, file("a"), file("b"))
    log.link(2, file("x"), file("a"))
    log.write(3, file("a"))

    assert log.found(file("x")) == [Found(2, "link"), Found(3, "write")]
    assert log.found(file("b")) == [Found(1, "rename")]


@pytest.mark.os_agnostic
def test_the_chain_ends_where_a_link_took_the_name(log: TraceLog) -> None:
    log.rename(1, file("old"), file("a"))
    log.link(2, file("x"), file("a"))
    log.rename(3, file("a"), file("c"))

    assert log.found(file("c")) == [Found(2, "link"), Found(3, "rename")]


@pytest.mark.os_agnostic
@pytest.mark.parametrize("order", ["xy", "yx", "xyx", "yxy"])
def test_writes_through_two_links_have_the_times_of_the_first_and_the_last(log: TraceLog, order: str) -> None:
    log.link(1, file("x"), file("y"))
    for name in order:
        log.write(2, file(name))

    writes = [act for act in log.acts(file("x")) if act.effect == ChangeEffect.WRITE]
    assert [(act.events, act.first_time, act.last_time) for act in writes] == [(len(order), "t2", f"t{len(order) + 1}")]


@pytest.mark.os_agnostic
def test_only_the_new_name_was_given_by_the_link(log: TraceLog) -> None:
    log.link(1, file("x"), file("y"))

    assert log.naming(file("x")) == []
    assert log.naming(file("y")) == [1]
    assert log.naming(file("x"), file("y")) == [1]


@pytest.mark.os_agnostic
def test_in_a_chain_of_links_each_name_was_given_by_its_own(log: TraceLog) -> None:
    log.link(1, file("x"), file("y"))
    log.link(2, file("y"), file("z"))

    assert log.found(file("y")) == [Found(1, "link"), Found(2, "link")]
    assert [log.naming(file(name)) for name in "xyz"] == [[], [1], [2]]


@pytest.mark.os_agnostic
def test_a_name_taken_away_and_given_back_by_a_link_was_given_by_that_link(log: TraceLog) -> None:
    log.link(1, file("x"), file("y"))
    log.delete(2, file("x"))
    log.link(1, file("y"), file("x"))

    assert log.found(file("x")) == [Found(1, "link", 2), Found(2, "delete")]
    assert log.naming(file("x")) == log.naming(file("y")) == [1]


@pytest.mark.os_agnostic
def test_a_name_made_anew_was_not_given_by_the_link_before(log: TraceLog) -> None:
    log.link(1, file("x"), file("y"))
    log.delete(2, file("y"))
    log.create(3, file("y"))
    log.link(4, file("y"), file("z"))

    assert log.naming(file("y")) == []


@pytest.mark.os_agnostic
def test_a_link_of_a_name_to_itself_gave_no_name(log: TraceLog) -> None:
    log.link(1, file("x"), file("X"))

    assert log.found(file("x")) == [Found(1, "link")]
    assert log.naming(file("x")) == []


# --- the registry ---


@pytest.mark.os_agnostic
def test_a_renamed_key_takes_its_values_and_subkeys_along(log: TraceLog) -> None:
    log.write(1, value("K", "v"))
    log.create(2, key("K\\S"))
    log.write(3, value("K\\S", "w"))
    log.rename(4, key("K"), key("M"))
    moved = Found(4, "rename", via="HKCU\\K -> HKCU\\M")

    assert log.found(value("M", "v")) == [Found(1, "write"), moved]
    assert log.found(key("M\\S")) == [Found(2, "create"), moved]
    assert log.found(value("M\\S", "w")) == [Found(3, "write"), moved]
    assert log.found(value("K", "v")) == [Found(1, "write"), moved]


@pytest.mark.os_agnostic
def test_a_value_named_like_a_renamed_key_stays(log: TraceLog) -> None:
    log.write(1, value("P", "foo"))
    log.create(2, key("P\\foo"))
    log.rename(3, key("P\\foo"), key("P\\bar"))
    log.write(4, value("P", "foo"))

    assert log.found(value("P", "foo")) == [Found(1, "write"), Found(4, "write")]
    assert log.found(value("P", "bar")) == []


@pytest.mark.os_agnostic
def test_a_value_named_like_a_deleted_key_lives_on(log: TraceLog) -> None:
    log.write(1, value("P", "foo"))
    log.delete(2, key("P\\foo"))
    log.write(3, value("P", "foo"))

    assert log.found(value("P", "foo")) == [Found(1, "write"), Found(3, "write")]


@pytest.mark.os_agnostic
def test_a_value_set_again_after_its_deletion_moves_with_its_key(log: TraceLog) -> None:
    log.delete(1, value("K", "v"))
    log.write(2, value("K", "v"))
    log.rename(3, key("K"), key("K2"))

    assert log.found(value("K2", "v")) == [
        Found(2, "write"),
        Found(3, "rename", via="HKCU\\K -> HKCU\\K2"),
    ]


@pytest.mark.os_agnostic
def test_a_value_set_again_under_two_names_of_its_key_is_one_value(log: TraceLog) -> None:
    log.rename(1, key("K"), key("M"))
    log.delete(2, value("M", "v"))
    log.add(3, ChangeEffect.READ, value("K", "v"))
    log.add(3, ChangeEffect.READ, value("M", "v"))
    log.write(4, value("K", "v"))
    log.write(5, value("M", "v"))

    current = [found for found in log.found(value("M", "v")) if found.effect == "write"]
    assert current == [Found(4, "write"), Found(5, "write")]


@pytest.mark.os_agnostic
def test_a_value_of_a_key_made_anew_has_its_old_writer_as_earlier(log: TraceLog) -> None:
    log.write(1, value("K", "v"))
    log.delete(2, key("K"))
    log.create(3, key("K"))
    log.write(4, value("K", "v"))

    assert log.found(value("K", "v")) == [
        Found(1, "write", 1, EARLIER),
        Found(2, "delete", 1, EARLIER, "HKCU\\K"),
        Found(4, "write"),
    ]


@pytest.mark.os_agnostic
def test_a_value_of_a_key_replaced_by_another_has_its_old_writer_as_earlier(log: TraceLog) -> None:
    log.write(1, value("M", "v"))
    log.rename(2, key("K"), key("M"))
    log.write(3, value("M", "v"))

    assert log.found(value("M", "v")) == [
        Found(1, "write", 1, EARLIER),
        Found(2, "rename", via="HKCU\\K -> HKCU\\M"),
        Found(3, "write"),
    ]


@pytest.mark.os_agnostic
def test_what_is_made_through_the_old_name_of_a_key_is_found_under_the_new_one(log: TraceLog) -> None:
    log.rename(1, key("K"), key("M"))
    log.create(2, key("K\\Sub"))
    log.write(3, value("K", "v"))

    assert Found(2, "create") in log.found(key("M\\Sub"))
    assert Found(3, "write") in log.found(value("M", "v"))


@pytest.mark.os_agnostic
def test_a_subkey_renamed_through_the_old_name_of_its_key_stays_in_the_key(log: TraceLog) -> None:
    log.rename(1, key("K"), key("M"))
    log.rename(2, key("K\\A"), key("K\\B"))
    log.write(3, value("M\\B", "v"))

    assert Found(2, "rename", via="HKCU\\K\\A -> HKCU\\K\\B") in log.found(value("M\\B", "v"))


@pytest.mark.os_agnostic
def test_a_value_set_through_the_old_key_follows_a_subkey_renamed_after_it(log: TraceLog) -> None:
    log.rename(1, key("K"), key("M"))
    log.rename(2, key("M\\S"), key("M\\T"))
    log.write(3, value("K\\S", "v"))

    assert Found(3, "write") in log.found(value("M\\T", "v"))


@pytest.mark.os_agnostic
def test_a_key_made_through_two_old_names_is_found_under_the_last(log: TraceLog) -> None:
    log.rename(1, key("K"), key("M"))
    log.rename(2, key("M\\S"), key("M\\T"))
    log.create(3, key("K\\S\\New"))
    log.write(4, key("K\\S\\New"))

    assert log.found(key("M\\T\\New"))[-2:] == [Found(3, "create"), Found(4, "write")]


@pytest.mark.os_agnostic
def test_a_key_made_where_a_subkey_was_renamed_away_is_a_key_of_its_own(log: TraceLog) -> None:
    log.rename(1, key("K"), key("M"))
    log.rename(2, key("M\\S"), key("M\\T"))
    log.create(3, key("K\\S"))
    log.write(4, value("K\\S", "v"))

    assert Found(4, "write") in log.found(value("M\\S", "v"))
    assert Found(4, "write") not in log.found(value("M\\T", "v"))


@pytest.mark.os_agnostic
def test_a_key_made_again_under_its_old_name_is_a_key_of_its_own(log: TraceLog) -> None:
    log.rename(1, key("K"), key("M"))
    log.create(2, key("K"))
    log.write(3, value("K", "v"))

    assert Found(3, "write") in log.found(value("K", "v"))
    assert Found(3, "write") not in log.found(value("M", "v"))


@pytest.mark.os_agnostic
def test_a_value_name_with_a_backslash_follows_its_key(log: TraceLog) -> None:
    log.write(1, value("K", "back\\slash"))
    log.rename(2, key("K"), key("M"))

    assert log.found(value("M", "back\\slash")) == [
        Found(1, "write"),
        Found(2, "rename", via="HKCU\\K -> HKCU\\M"),
    ]


@pytest.mark.os_agnostic
def test_a_deleted_key_explains_a_value_without_events(log: TraceLog) -> None:
    log.delete(1, key("K"))

    assert log.found(value("K", "v")) == [Found(1, "delete", via="HKCU\\K")]


@pytest.mark.os_agnostic
def test_a_deleted_key_does_not_explain_a_value_of_its_parent_key(log: TraceLog) -> None:
    log.delete(1, key("P\\K"))

    assert log.found(value("P", "v")) == []


@pytest.mark.os_agnostic
def test_a_loaded_hive_explains_a_value_three_levels_down(log: TraceLog) -> None:
    log.add(1, ChangeEffect.HIVE, key("Hive"))

    loaded = [Found(1, "hive", via="HKCU\\HIVE")]
    assert log.found(value("Hive\\A\\B", "v")) == loaded
    assert log.found(value("Hive", "v")) == loaded
    assert log.found(key("Hive\\A")) == loaded
    assert log.found(key("Hive")) == [Found(1, "hive")]


# --- the folder or key around it ---


@pytest.mark.os_agnostic
def test_a_move_changes_the_folder_on_both_sides(log: TraceLog) -> None:
    log.rename(1, file("p\\a"), file("q\\a"))

    assert log.found(file("p")) == [Found(1, "child")]
    assert log.found(file("q")) == [Found(1, "child")]


@pytest.mark.os_agnostic
def test_a_rename_within_a_folder_is_one_event_of_the_folder(log: TraceLog) -> None:
    log.rename(1, file("p\\a"), file("p\\b"))

    assert log.found(file("p")) == [Found(1, "child")]


@pytest.mark.os_agnostic
def test_what_is_made_linked_or_deleted_changes_the_folder_and_a_write_does_not(log: TraceLog) -> None:
    log.create(1, file("p\\a"))
    log.write(2, file("p\\a"))
    log.link(3, file("p\\a"), file("q\\a"))
    log.delete(4, file("p\\a"))

    assert log.found(file("p")) == [Found(1, "child"), Found(4, "child")]
    assert log.found(file("q")) == [Found(3, "child")]


@pytest.mark.os_agnostic
def test_a_set_or_deleted_value_changes_its_key(log: TraceLog) -> None:
    log.write(1, value("K", "v"))
    log.write(1, value("K", "v"))
    log.delete(2, value("K", "v"))
    log.add(3, ChangeEffect.READ, value("K", "v"))

    assert log.found(key("K")) == [Found(1, "child", 2), Found(2, "child")]


# --- reading ---


@pytest.mark.os_agnostic
def test_events_and_questions_can_alternate(log: TraceLog) -> None:
    log.write(1, file("a"))
    assert log.found(file("a")) == [Found(1, "write")]
    log.write(1, file("a"))
    log.rename(2, file("a"), file("b"))
    assert log.found(file("a")) == [Found(1, "write", 2), Found(2, "rename")]
    log.write(1, file("a"))

    assert log.found(file("b")) == [Found(1, "write", 3), Found(2, "rename")]


@pytest.mark.os_agnostic
def test_the_same_question_twice_gives_the_same_answer(log: TraceLog) -> None:
    log.write(1, file("a"))
    log.rename(2, file("a"), file("b"))

    assert log.acts(file("b")) == log.acts(file("b"))
    assert log.found(file("b")) == [Found(1, "write"), Found(2, "rename")]


@pytest.mark.os_agnostic
def test_an_act_reached_under_two_names_of_one_change_counts_once(log: TraceLog) -> None:
    log.write(1, file("a"))
    log.rename(2, file("a"), file("b"))
    log.write(1, file("b"))

    assert log.found(file("b"), file("a")) == [Found(1, "write", 2), Found(2, "rename")]
    assert log.found(file("a"), file("b")) == [Found(1, "write", 2), Found(2, "rename")]


@pytest.mark.os_agnostic
def test_an_act_current_for_one_name_of_a_change_is_not_earlier_for_the_change(log: TraceLog) -> None:
    """``a`` moved to ``b`` and was made again: at ``a`` the first write is over, at ``b`` it is the content."""
    log.write(1, file("a"))
    log.rename(2, file("a"), file("b"))
    log.create(3, file("a"))
    both = [Found(1, "write"), Found(2, "rename"), Found(3, "create")]

    assert log.found(file("b"), file("a")) == both
    assert log.found(file("a"), file("b")) == both


@pytest.mark.os_agnostic
def test_an_iteration_overtaken_by_another_question_is_refused(log: TraceLog) -> None:
    log.write(1, file("a"))
    log.write(2, file("a"))
    acts = log.trace.acts_on([file("a").looked_up])
    next(acts)
    log.found(file("b"))

    with pytest.raises(RuntimeError, match="another question"):
        next(acts)


@pytest.mark.os_agnostic
def test_an_iteration_overtaken_by_an_event_is_refused(log: TraceLog) -> None:
    log.write(1, file("a"))
    log.write(2, file("a"))
    acts = log.trace.acts_on([file("a").looked_up])
    next(acts)
    log.write(3, file("a"))

    with pytest.raises(RuntimeError, match="another question"):
        next(acts)


@pytest.mark.os_agnostic
def test_random_logs_name_exactly_the_writers_of_every_file(tmp_path: Path) -> None:
    """The writes found for a name, those marked earlier left out, are the writes its file had under any name."""
    done: Counter[str] = Counter()

    # derandomize makes the logs the same in every run; one log is a few hundred events.
    @settings(max_examples=25, derandomize=True, deadline=None, database=None)
    @given(st.randoms(use_true_random=True))
    def run(source: Random) -> None:
        with TraceStore(create_partial(tmp_path / "trace")) as trace:
            model = ModelledFiles(TraceLog(trace), source)
            for step in range(300):
                model.step()
                if step % 20 == 0:
                    _assert_writers(model, step=step)
            _assert_writers(model, step=300)
            done.update(model.done)

    run()

    assert set(done) == set(MODELLED)
    assert min(done.values()) > 50, done


def _assert_writers(model: ModelledFiles, *, step: int) -> None:
    for path in model.files:
        found = model.log.found(file("\\".join(path)))
        writes = Counter({one.process: one.events for one in found if one.effect == "write" and not one.earlier})
        assert writes == model.written(path), (step, path)


# --- the bounds of what is held in memory, and the file ---


@pytest.mark.os_agnostic
def test_no_event_is_lost_when_the_waiting_acts_and_the_known_names_overflow(log: TraceLog) -> None:
    names = [file(f"n{number}") for number in range(6_000)]
    for name in names * 2:
        log.write(1, name)

    assert all(log.found(name) == [Found(1, "write", 2)] for name in names[::500])


@pytest.mark.os_agnostic
def test_text_no_database_can_hold_is_written_as_its_escape(log: TraceLog) -> None:
    lone = chr(0xDC80)
    a, b = file("a"), file("b")
    log.trace.record(
        TracedEvent(
            subject=a.subject,
            shown_path=f"C:\\a{lone}",
            process_id=1,
            operation=f"Odd{lone}",
            effect=ChangeEffect.RENAME,
            time=f"t{lone}",
            new_subject=b.subject,
            new_shown_path=f"C:\\b{lone}",
        )
    )

    (act,) = log.acts(file("b\\x"))
    assert (act.operation, act.first_time, act.via) == ("Odd\\udc80", "t\\udc80", "C:\\a\\udc80 -> C:\\b\\udc80")


@pytest.mark.os_agnostic
def test_a_closed_trace_refuses_with_the_name_of_its_file(tmp_path: Path) -> None:
    partial = create_partial(tmp_path / "trace")
    trace = TraceStore(partial)
    trace.close()
    trace.close()

    with pytest.raises(StoreAccessError, match="cannot access the store") as refused:
        TraceLog(trace).create(1, file("a"))
    assert str(partial) in str(refused.value)
    with pytest.raises(StoreAccessError, match="cannot access the store"):
        TraceLog(trace).found(file("a"))


@pytest.mark.os_agnostic
def test_leaving_the_context_closes_the_file_so_it_can_be_deleted(tmp_path: Path) -> None:
    partial = create_partial(tmp_path / "trace")
    with pytest.raises(KeyError), TraceStore(partial) as trace:
        TraceLog(trace).write(1, file("a"))
        raise KeyError
    partial.unlink()

    assert list(tmp_path.iterdir()) == []


def _tower(letter: str) -> str:
    """A path of 512 names with the drive; two of them in one path are beyond the bound."""
    return "\\".join([letter] * 511)


@pytest.mark.os_agnostic
def test_what_a_move_would_take_beyond_the_bound_is_followed_no_further(log: TraceLog) -> None:
    log.create(1, file(f"new\\{_tower('a')[:-8]}\\f"))
    log.create(1, file("new\\g"))
    log.rename(2, file("new"), file(_tower("b")))

    assert log.found(file(f"{_tower('b')}\\g"))[0] == Found(1, "create")
    assert log.found(file(f"{_tower('b')}\\{_tower('a')[:-8]}\\f")) == []


@pytest.mark.os_agnostic
def test_an_event_under_an_old_name_that_leads_beyond_the_bound_stays_there(log: TraceLog) -> None:
    log.rename(2, file("old"), file(_tower("b")))
    log.write(1, file(f"old\\{_tower('a')[:-8]}"))
    log.write(1, file("old\\g"))

    assert Found(1, "write") in log.found(file(f"{_tower('b')}\\g"))
    assert Found(1, "write") in log.found(file(f"old\\{_tower('a')[:-8]}"))


@pytest.mark.os_agnostic
def test_a_value_moves_with_its_key_only_within_the_bound(log: TraceLog) -> None:
    log.write(1, value("Old", "v"))
    log.write(1, value(f"Old\\{_tower('a')[:-8]}", "v"))
    log.rename(2, key("Old"), key(_tower("b")))

    assert log.found(value(_tower("b"), "v"))[0] == Found(1, "write")
    assert log.found(value(f"{_tower('b')}\\{_tower('a')[:-8]}", "v")) == []


@pytest.mark.os_agnostic
def test_an_old_name_that_a_move_leads_beyond_the_bound_is_followed_no_further(log: TraceLog) -> None:
    log.rename(2, file("old"), file(f"top\\{_tower('a')[:-8]}"))
    log.rename(2, file("top"), file(_tower("b")))
    log.rename(2, file(_tower("b")), file("short"))
    log.write(1, file("old\\g"))

    assert Found(1, "write") in log.found(file("old\\g"))
    assert Found(1, "write") not in log.found(file(f"short\\{_tower('a')[:-8]}\\g"))


@pytest.mark.os_agnostic
def test_a_new_name_beside_an_old_one_is_kept_when_the_folder_would_make_it_too_long(log: TraceLog) -> None:
    longer = file("old\\" + "n" * 900)
    log.rename(2, file("old"), file("\\".join(["d" * 319] * 100)))
    log.write(1, file("old\\a"))
    log.rename(2, file("old\\a"), longer)

    assert Found(1, "write") in log.found(longer)


_TOWERS = """
import sys
from pathlib import Path

sys.path.insert(0, sys.argv[1])
from trace_log import TraceLog, file, key, value
from sysdelta.adapters.store.connection import create_partial
from sysdelta.adapters.store.trace import TraceStore

rounds = int(sys.argv[3])
tower = "\\\\".join(["d"] * 500)
with TraceStore(create_partial(Path(sys.argv[2]))) as trace:
    log = TraceLog(trace)
    # Forwards: each round puts 500 names in front of all names so far.
    for number in range(rounds):
        log.write(1, file(f"f{number}\\\\x"))
        log.rename(1, file(f"f{number}"), file(f"f{number + 1}\\\\{tower}"))
        log.write(1, file(f"f0\\\\x"))
        log.write(1, value(f"k{number}\\\\x", "v"))
        log.rename(1, key(f"k{number}"), key(f"k{number + 1}\\\\{tower}"))
    log.found(file(f"f{rounds}\\\\x"))
    # Backwards: each step from the last name to the first puts 500 names between.
    for number in range(rounds):
        log.rename(1, file(f"b{number}\\\\{tower}"), file(f"b{number + 1}"))
    log.found(file(f"b{rounds}\\\\x"))
"""


@pytest.mark.os_posix
def test_memory_does_not_grow_with_names_that_moves_put_together(tmp_path: Path) -> None:
    peaks: list[int] = []
    for rounds in (5, 40):
        command = [sys.executable, "-c", _TOWERS, str(Path(__file__).parent), str(tmp_path / f"{rounds}"), str(rounds)]
        exit_code, peak = run_and_measure(command)
        assert exit_code == 0
        peaks.append(peak)

    assert peaks[1] <= peaks[0] * 1.3, peaks


@pytest.fixture
def plans() -> Iterator[dict[str, str]]:
    """The query plan of each statement of the store, on its empty schema."""
    connection = sqlite3.connect(":memory:")
    try:
        connection.executescript(TRACE_SCHEMA)
        yield {
            sql: " | ".join(row[-1] for row in connection.execute(f"EXPLAIN QUERY PLAN {sql}", _Zeros()))
            for sql in STATEMENTS
        }
    finally:
        connection.close()


class _Zeros(dict[str, int]):
    """A value for every parameter a statement names; a query plan does not depend on it."""

    def __missing__(self, name: str) -> int:
        return 0


@pytest.mark.os_agnostic
def test_every_name_range_is_searched_between_two_bounds(plans: dict[str, str]) -> None:
    for sql in RANGE_STATEMENTS:
        assert (
            "name>? AND name<?" in plans[sql] or "old>? AND old<?" in plans[sql] or "new>? AND new<?" in plans[sql]
        ), (
            sql,
            plans[sql],
        )


@pytest.mark.os_agnostic
def test_no_statement_reads_a_whole_table(plans: dict[str, str]) -> None:
    assert set(RANGE_STATEMENTS) < set(STATEMENTS)
    for sql, plan in plans.items():
        for table in ("names", "lives", "acts", "marks", "aliases", "moves"):
            assert f"SCAN {table}" not in plan, (sql, plan)


_MANY_NAMES = """
import sys
from pathlib import Path

sys.path.insert(0, sys.argv[1])
from trace_log import Found, TraceLog, file
from sysdelta.adapters.store.connection import create_partial
from sysdelta.adapters.store.trace import TraceStore

names = int(sys.argv[3])
with TraceStore(create_partial(Path(sys.argv[2]))) as trace:
    log = TraceLog(trace)
    for number in range(names):
        log.write(1, file(f"folder\\\\file number {number}"))
    log.rename(2, file("folder"), file("moved"))
    found = log.found(file(f"moved\\\\file number {names - 1}"))
    assert [one[:3] for one in found] == [(1, "write", 1), (2, "rename", 1)], found
"""


@pytest.mark.os_posix
def test_memory_does_not_grow_with_the_number_of_names(tmp_path: Path) -> None:
    """The smaller log does not fill SQLite's page cache of 64 MiB and the larger one does, so that much is allowed.

    Names kept in memory would take more: 300,000 of them are over 100 MiB of Python objects.
    """
    peaks: list[int] = []
    for names in (100_000, 400_000):
        output = tmp_path / f"trace{names}"
        exit_code, peak = run_and_measure(
            [sys.executable, "-c", _MANY_NAMES, str(Path(__file__).parent), str(output), str(names)]
        )
        assert exit_code == 0
        peaks.append(peak)

    assert peaks[1] <= peaks[0] * 1.3 + 64 * 1024 * 1024, peaks
