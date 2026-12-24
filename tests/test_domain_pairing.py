"""How a diff pairs the entries of two snapshots of one root: same name first, then a case-only rename."""

from __future__ import annotations

import tracemalloc
from itertools import groupby
from typing import TYPE_CHECKING

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from sysdelta.domain.enums import EntryKind
from sysdelta.domain.pairing import EntryPair, pair_entries
from sysdelta.domain.paths import match_key
from sysdelta.domain.records import FileRecord

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator
    from collections.abc import Set as AbstractSet

SHARP_S = chr(0xDF)
UNIT_SEPARATOR = chr(0x1F)
#: DESERET CAPITAL LETTER LONG I and its small form: a case pair outside the BMP.
DESERET_CAPITAL, DESERET_SMALL = chr(0x10400), chr(0x10428)

#: What names are built from: case pairs, a one-to-many fold, a character that sorts below every
#: letter, and characters on both sides of the surrogate range, where UTF-16 order differs.
FRAGMENTS = ("a", "A", "ss", "SS", SHARP_S, UNIT_SEPARATOR, DESERET_CAPITAL, DESERET_SMALL, chr(0xFFFD), "/")

SMALL_GROUP = 2_000
LARGE_GROUP = 40_000

Identity = tuple[str, str | None]
Row = tuple[str, Identity | None, Identity | None]


def _record(rel_path: str, name_key: str | None = None) -> FileRecord:
    return FileRecord(rel_path=rel_path, kind=EntryKind.FILE, name_key=name_key)


def _identity(record: FileRecord) -> Identity:
    return record.rel_path, record.name_key


def _owned(own: AbstractSet[Identity]) -> Callable[[FileRecord | None, FileRecord | None], bool]:
    """The answer to "is it sysdelta's own" for an entry whose every side is among *own*."""

    def is_own(old: FileRecord | None, new: FileRecord | None) -> bool:
        return all(_identity(record) in own for record in (old, new) if record is not None)

    return is_own


def _stream(names: Iterable[Identity], *, case_insensitive: bool = True) -> list[tuple[str, FileRecord]]:
    """The entries in the order a snapshot is read: by folded path, then path, then raw name."""
    rows = [(match_key(path, case_insensitive=case_insensitive), _record(path, raw)) for path, raw in names]
    return sorted(rows, key=lambda row: (row[0], row[1].rel_path, row[1].name_key or ""))


def _rows(pairs: Iterable[EntryPair[FileRecord]]) -> list[Row]:
    return [
        (key, None if old is None else _identity(old), None if new is None else _identity(new))
        for key, old, new in pairs
    ]


def _paired(
    old: Iterable[str | Identity],
    new: Iterable[str | Identity],
    *,
    own: frozenset[Identity] = frozenset(),
    case_insensitive: bool = True,
) -> list[Row]:
    """The rows of a diff of the two name lists; a bare string is a name that is valid text."""

    def identities(names: Iterable[str | Identity]) -> list[Identity]:
        return [(name, None) if isinstance(name, str) else name for name in names]

    return _rows(
        pair_entries(
            _stream(identities(old), case_insensitive=case_insensitive),
            _stream(identities(new), case_insensitive=case_insensitive),
            is_own=_owned(own),
        )
    )


def _by_the_rule(old: set[Identity], new: set[Identity], own: set[Identity]) -> set[Row]:
    """The pairing rule stated over whole sets, with no regard for memory."""
    rows: set[Row] = set()
    for key in {match_key(path, case_insensitive=True) for path, _ in old | new}:
        olds = {name for name in old if match_key(name[0], case_insensitive=True) == key}
        news = {name for name in new if match_key(name[0], case_insensitive=True) == key}
        rows |= {(key, name, name) for name in olds & news}
        left_old, left_new = olds - news, news - olds
        rows |= {(key, name, None) for name in left_old & own} | {(key, None, name) for name in left_new & own}
        left_old, left_new = left_old - own, left_new - own
        if len(left_old) == 1 and len(left_new) == 1:
            rows.add((key, left_old.pop(), left_new.pop()))
        rows |= {(key, name, None) for name in left_old} | {(key, None, name) for name in left_new}
    return rows


_paths = st.lists(st.sampled_from(FRAGMENTS), min_size=1, max_size=3).map("".join)
_names = st.sets(st.tuples(_paths, st.sampled_from([None, "61", "ff"])), max_size=8)


@pytest.mark.os_agnostic
def test_entries_with_the_same_name_are_paired() -> None:
    assert _paired(["a", "b"], ["a", "b"]) == [
        ("a", ("a", None), ("a", None)),
        ("b", ("b", None), ("b", None)),
    ]


@pytest.mark.os_agnostic
def test_a_name_created_beside_its_case_variant_is_added() -> None:
    rows = _paired(["a"], ["A", "a"])

    assert set(rows) == {("a", ("a", None), ("a", None)), ("a", None, ("A", None))}
    assert len(rows) == 2


@pytest.mark.os_agnostic
def test_a_name_deleted_beside_its_case_variant_is_deleted_and_a_separator_changes_nothing() -> None:
    suffixed = f"a{UNIT_SEPARATOR}a"

    rows = _paired(["A", "a", suffixed], ["a", suffixed])

    assert set(rows) == {
        ("a", ("A", None), None),
        ("a", ("a", None), ("a", None)),
        (suffixed, (suffixed, None), (suffixed, None)),
    }
    assert len(rows) == 3


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    ("before", "after"),
    [("a", "A"), ("strasse", f"stra{SHARP_S}e"), (DESERET_CAPITAL, DESERET_SMALL), ("D/x", "d/x")],
)
def test_the_one_name_left_on_each_side_is_a_case_only_rename(before: str, after: str) -> None:
    assert _paired([before], [after]) == [
        (match_key(before, case_insensitive=True), (before, None), (after, None)),
    ]


@pytest.mark.os_agnostic
def test_two_names_left_on_one_side_are_not_guessed() -> None:
    rows = _paired(["Ab", "aB"], ["AB"])

    assert set(rows) == {("ab", ("Ab", None), None), ("ab", ("aB", None), None), ("ab", None, ("AB", None))}
    assert len(rows) == 3


@pytest.mark.os_agnostic
def test_two_names_that_differ_only_in_undecodable_bytes_are_two_entries() -> None:
    escaped = r"\udcff"

    rows = _paired([(escaped, None), (escaped, "ff")], [(escaped, "ff")])

    assert set(rows) == {(escaped, (escaped, None), None), (escaped, (escaped, "ff"), (escaped, "ff"))}


@pytest.mark.os_agnostic
def test_an_own_entry_is_not_paired_with_a_users_case_variant() -> None:
    own = frozenset({("out", None)})

    assert set(_paired(["out"], ["OUT"], own=own)) == {("out", ("out", None), None), ("out", None, ("OUT", None))}
    assert set(_paired(["OUT"], ["out"], own=own)) == {("out", ("OUT", None), None), ("out", None, ("out", None))}


@pytest.mark.os_agnostic
def test_an_own_entry_left_over_does_not_hide_a_users_case_only_rename() -> None:
    rows = _paired(["Out", "out"], ["OUT"], own=frozenset({("out", None)}))

    assert set(rows) == {("out", ("out", None), None), ("out", ("Out", None), ("OUT", None))}


@pytest.mark.os_agnostic
def test_an_own_entry_on_both_sides_is_paired_by_its_name() -> None:
    assert _paired(["out"], ["out"], own=frozenset({("out", None)})) == [("out", ("out", None), ("out", None))]


@pytest.mark.os_agnostic
def test_a_root_that_respects_case_pairs_only_equal_names() -> None:
    assert _paired(["a"], ["A"], case_insensitive=False) == [("A", None, ("A", None)), ("a", ("a", None), None)]


@pytest.mark.os_agnostic
@settings(max_examples=2_000, deadline=None)
@given(old=_names, new=_names, own=_names)
def test_the_streamed_pairing_equals_the_rule_stated_over_sets(
    old: set[Identity], new: set[Identity], own: set[Identity]
) -> None:
    rows = _rows(pair_entries(_stream(old), _stream(new), is_own=_owned(own)))

    assert set(rows) == _by_the_rule(old, new, own)
    assert len(rows) == len(set(rows))
    assert [key for key, _ in groupby(key for key, _, _ in rows)] == sorted({key for key, _, _ in rows})


def _case_variants(count: int, *, odd: bool) -> Iterator[tuple[str, FileRecord]]:
    """*count* names that fold to one, ascending; the odd and the even ones share no name."""
    folded = "a" * 20
    for index in range(count):
        bits = f"{index * 2 + odd:020b}"
        yield folded, _record("".join("a" if bit == "1" else "A" for bit in bits))


def _peak_of_pairing(count: int, *, own: bool) -> int:
    """Peak traced bytes of pairing one group with *count* unmatched names on each side."""
    pairs = pair_entries(
        _case_variants(count, odd=False), _case_variants(count, odd=True), is_own=lambda _old, _new: own
    )
    tracemalloc.start()
    try:
        rows = sum(1 for _ in pairs)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert rows == 2 * count
    return peak


@pytest.mark.os_agnostic
@pytest.mark.parametrize("own", [False, True])
def test_the_memory_of_one_large_group_does_not_grow_with_its_size(*, own: bool) -> None:
    # The first call loads what the loop needs, so neither measured run pays for it.
    _peak_of_pairing(10, own=own)

    small = _peak_of_pairing(SMALL_GROUP, own=own)
    large = _peak_of_pairing(LARGE_GROUP, own=own)

    # Holding the group would add 38,000 records a side, several MiB.
    assert large - small <= 16 * 1024, (small, large)
