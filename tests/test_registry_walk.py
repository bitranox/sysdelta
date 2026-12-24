"""The registry walk over synthetic hive files."""

from __future__ import annotations

import hashlib
from typing import TYPE_CHECKING

import pytest
from changing_key import ChangingKey
from hive_builder import HiveBuilder, K, V
from lib_registry import RegistryKeyAccessDeniedError, RegistryKeyNotFoundError, open_hive

from sysdelta.adapters.registry.walk import RegistryWalk
from sysdelta.domain.registry import RegistryKeyFailure, RegistryKeyRecord, RegistryValueRecord

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from pathlib import Path

    from lib_registry import HiveKey, KeyInfo, RawSubkey, RawValue

    from sysdelta.adapters.registry.walk import ReadableKey
    from sysdelta.domain.registry import RegistryItem

pytestmark = pytest.mark.os_agnostic

TREE = K(
    "ROOT",
    values=[V("", b"r")],
    subkeys=[
        K("A", values=[V("x", b"1"), V("y", b"22", 1)], subkeys=[K("Deep", written=7)], written=5),
        K("B"),
    ],
    written=3,
)


def _lines(items: Iterator[RegistryItem]) -> list[str]:
    lines: list[str] = []
    for item in items:
        match item:
            case RegistryKeyRecord():
                state = f" {item.error}" if item.unread else f" @{item.last_write}"
                lines.append(f"{item.key_no} key {item.path!r}{state}")
            case RegistryValueRecord():
                lines.append(f"{item.key_no} value {item.name!r} {item.reg_type} {item.data!r}")
            case RegistryKeyFailure():
                lines.append(f"{item.key_no} failure {item.error} unread={item.unread}")
    return lines


def _hive(tmp_path: Path, tree: K) -> Path:
    path = tmp_path / "test.hiv"
    path.write_bytes(HiveBuilder().build(tree).data)
    return path


def _walked(path: Path, *, keep: int = 100, with_subkeys: bool = True) -> list[str]:
    with open_hive(path) as hive:
        walk = RegistryWalk(keep_data_max_bytes=keep, with_subkeys=with_subkeys)
        return _lines(walk.items(lambda: hive.root))


def test_a_key_comes_before_its_values_and_these_before_its_subkeys(tmp_path: Path) -> None:
    assert _walked(_hive(tmp_path, TREE)) == [
        "0 key '' @3",
        "0 value '' 3 b'r'",
        "1 key 'A' @5",
        "1 value 'x' 3 b'1'",
        "1 value 'y' 1 b'22'",
        "2 key 'A\\\\Deep' @7",
        "3 key 'B' @0",
    ]


def test_without_subkeys_only_the_start_key_is_read(tmp_path: Path) -> None:
    assert _walked(_hive(tmp_path, TREE), with_subkeys=False) == ["0 key '' @3", "0 value '' 3 b'r'"]


def test_data_over_the_limit_keeps_its_size_and_hash(tmp_path: Path) -> None:
    path = _hive(tmp_path, K("ROOT", values=[V("at", b"a" * 10), V("over", b"b" * 11)]))
    with open_hive(path) as hive:
        items = list(RegistryWalk(keep_data_max_bytes=10).items(lambda: hive.root))
    values = [item for item in items if isinstance(item, RegistryValueRecord)]
    assert [(value.name, value.size, value.data) for value in values] == [("at", 10, b"a" * 10), ("over", 11, None)]
    assert values[1].data_hash == hashlib.sha256(b"b" * 11).digest()


def test_names_no_store_can_hold_are_escaped(tmp_path: Path) -> None:
    sign = chr(0x241B)
    tree = K("ROOT", subkeys=[K("a\0b", values=[V("v\0", b"1"), V("p\\q", b"2")])])
    assert _walked(_hive(tmp_path, tree))[1:] == [
        f"1 key 'a{sign}0000b' @0",
        f"1 value 'v{sign}0000' 3 b'1'",
        "1 value 'p\\\\q' 3 b'2'",
    ]


class _Guarded:
    """A key of a hive that refuses what Windows can refuse for a live key."""

    def __init__(self, key: HiveKey, refused: dict[str, Exception], opened: list[str], name: str = "") -> None:
        self._key, self._refused, self._opened, self._name = key, refused, opened, name
        opened.append(name)

    def _check(self, action: str) -> None:
        error = self._refused.get(f"{action} {self._name}")
        if error is not None:
            raise error

    def info(self) -> KeyInfo:
        self._check("info")
        return self._key.info()

    def subkeys(self) -> Iterator[RawSubkey]:
        yield from self._key.subkeys()
        self._check("subkeys")

    def values(self) -> Iterator[RawValue]:
        yield from self._key.values()
        self._check("values")

    def open_subkey(self, name: str) -> _Guarded:
        error = self._refused.get(f"open {name}")
        if error is not None:
            raise error
        return _Guarded(self._key.open_subkey(name), self._refused, self._opened, name)

    def close(self) -> None:
        self._opened.remove(self._name)


@pytest.mark.parametrize("after", [["B", "C", "D"], ["0", "A", "B", "C", "D"]])
def test_a_sibling_that_comes_or_goes_moves_no_other_key_out_of_the_walk(after: list[str]) -> None:
    names = ["A", "B", "C", "D"]

    def change() -> None:
        names[:] = after

    changes: dict[str, Callable[[], None]] = {"\\B": change}
    walk = RegistryWalk(keep_data_max_bytes=100, names_first=True)
    lines = _lines(walk.items(lambda: ChangingKey({"": names}, "", changes)))
    assert [line.split("'")[1] for line in lines] == ["", "A", "B", "C", "D"]
    assert changes == {}


def test_a_listing_that_breaks_off_keeps_the_subkeys_it_gave(tmp_path: Path) -> None:
    opened: list[str] = []
    with open_hive(_hive(tmp_path, TREE)) as hive:
        walk = RegistryWalk(keep_data_max_bytes=100, names_first=True)
        lines = _lines(walk.items(lambda: _Guarded(hive.root, {"subkeys ": DENIED}, opened)))
    assert lines[-2:] == ["3 key 'B' @0", "0 failure RegistryKeyAccessDeniedError unread=True"]
    assert opened == []


@pytest.mark.parametrize("deleted_at", ["\\A", "\\C"])
def test_a_live_key_deleted_after_it_was_listed_is_left_out(deleted_at: str) -> None:
    names = ["A", "B", "C", "D"]
    changes: dict[str, Callable[[], None]] = {deleted_at: lambda: names.remove("C")}
    walk = RegistryWalk(keep_data_max_bytes=100, names_first=True)
    lines = _lines(walk.items(lambda: ChangingKey({"": names}, "", changes)))
    assert lines == ["0 key '' @1", "1 key 'A' @1", "2 key 'B' @1", "3 key 'D' @1"]


def test_the_subkeys_of_a_live_key_deleted_during_the_walk_are_left_out() -> None:
    names = ["A", "B"]
    tree = {"": names, "\\A": ["X", "Y"]}
    changes: dict[str, Callable[[], None]] = {"\\A\\X": lambda: names.remove("A")}
    walk = RegistryWalk(keep_data_max_bytes=100, names_first=True)
    lines = _lines(walk.items(lambda: ChangingKey(tree, "", changes)))
    assert lines == ["0 key '' @1", "1 key 'A' @1", "2 key 'B' @1"]


@pytest.mark.parametrize("refused", ["open A", "info A"])
def test_a_live_key_that_is_listed_but_not_found_is_noted_as_unread(tmp_path: Path, refused: str) -> None:
    with open_hive(_hive(tmp_path, TREE)) as hive:
        walk = RegistryWalk(keep_data_max_bytes=100, names_first=True)
        lines = _lines(walk.items(lambda: _Guarded(hive.root, {refused: GONE}, [])))
    assert lines[2:] == ["1 key 'A' RegistryKeyNotFoundError", "2 key 'B' @0"]


DENIED = RegistryKeyAccessDeniedError("denied")
GONE = RegistryKeyNotFoundError("gone")


@pytest.mark.parametrize(
    ("refused", "expected"),
    [
        ({"open A": DENIED}, ["1 key 'A' RegistryKeyAccessDeniedError", "2 key 'B' @0"]),
        ({"info A": GONE}, ["1 key 'A' RegistryKeyNotFoundError", "2 key 'B' @0"]),
        (
            {"values A": DENIED},
            [
                "1 key 'A' @5",
                "1 value 'x' 3 b'1'",
                "1 value 'y' 1 b'22'",
                "1 failure RegistryKeyAccessDeniedError unread=True",
                "2 key 'A\\\\Deep' @7",
                "3 key 'B' @0",
            ],
        ),
        (
            {"subkeys Deep": GONE},
            [
                "1 key 'A' @5",
                "1 value 'x' 3 b'1'",
                "1 value 'y' 1 b'22'",
                "2 key 'A\\\\Deep' @7",
                "2 failure RegistryKeyNotFoundError unread=True",
                "3 key 'B' @0",
            ],
        ),
    ],
)
def test_a_key_that_cannot_be_read_is_noted_and_the_walk_goes_on(
    tmp_path: Path, refused: dict[str, Exception], expected: list[str]
) -> None:
    still_open: list[str] = []
    with open_hive(_hive(tmp_path, TREE)) as hive:
        walk = RegistryWalk(keep_data_max_bytes=100)
        lines = _lines(walk.items(lambda: _Guarded(hive.root, refused, still_open)))
    assert lines[2:] == expected
    assert still_open == []


def test_a_start_key_that_cannot_be_opened_is_one_unread_record() -> None:
    def refuse() -> ReadableKey:
        raise DENIED

    lines = _lines(RegistryWalk(keep_data_max_bytes=1).items(refuse))
    assert lines == ["0 key '' RegistryKeyAccessDeniedError"]


def test_a_walk_given_up_half_way_closes_every_key(tmp_path: Path) -> None:
    still_open: list[str] = []
    with open_hive(_hive(tmp_path, TREE)) as hive:
        items = RegistryWalk(keep_data_max_bytes=1).items(lambda: _Guarded(hive.root, {}, still_open))
        for item in items:
            if isinstance(item, RegistryKeyRecord) and item.path == "A\\Deep":
                break
        assert still_open == ["", "A", "Deep"]
        close: Callable[[], None] = getattr(items, "close")  # noqa: B009 - an Iterator declares no close
        close()
    assert still_open == []


def test_a_damaged_record_is_noted_once_at_its_key(tmp_path: Path) -> None:
    image = HiveBuilder().build(TREE)
    for name in ("x", "y"):
        image.put(image.values["A", name], "<2s", b"??")
    path = tmp_path / "damaged.hiv"
    path.write_bytes(image.data)
    met: list[Exception] = []

    def take() -> Exception | None:
        first = met[0] if met else None
        met.clear()
        return first

    with open_hive(path, on_damage=met.append) as hive:
        walk = RegistryWalk(keep_data_max_bytes=100, take_damage=take)
        lines = _lines(walk.items(lambda: hive.root))
    assert lines[2:] == [
        "1 key 'A' @5",
        "1 failure RegistryHiveDamagedError unread=False",
        "2 key 'A\\\\Deep' @7",
        "3 key 'B' @0",
    ]
