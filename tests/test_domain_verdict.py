"""Judging one change by what was done to it."""

from __future__ import annotations

from typing import NamedTuple

import pytest

from sysdelta.domain.classify import NAME_FIELD
from sysdelta.domain.enums import ChangeEffect, DiffCategory, Explained
from sysdelta.domain.procmon import Verdict
from sysdelta.domain.procmon_paths import ChangeRow

pytestmark = pytest.mark.os_agnostic

_EFFECTS = (
    "create", "write", "metadata", "security", "delete", "rename", "link", "hive", "child",
    "write_back", "possible", "read", "failed",
)  # fmt: skip
#: How far each effect alone, in the order above, explains a change: y(es), p(ossible) or n(o). The link is the one
#: that gave the thing its name.
_EXPLAINED = {
    DiffCategory.ADDED: "yynnnyyynpnnn",
    DiffCategory.DELETED: "nnnnyynynpnnn",
    DiffCategory.MODIFIED: "yynnnyyynppnn",
    DiffCategory.SILENT: "yynnnyyynppnn",
    DiffCategory.TYPE_CHANGED: "ynynyyyynpnnn",
    DiffCategory.METADATA: "yyyyyyyyypnnn",
    # Without a changed field nothing says that a folder's own times changed, so a child is no cause.
    DiffCategory.SELF: "yyyyyyyynpnnn",
}
#: Which of them are listed as a cause.
_KEPT = {
    DiffCategory.ADDED: "yyyyyyyynynyy",
    DiffCategory.DELETED: "yyyyyyyynynyy",
    DiffCategory.MODIFIED: "yyyyyyyynyyyy",
    DiffCategory.SILENT: "yyyyyyyynyyyy",
    DiffCategory.TYPE_CHANGED: "yyyyyyyynynyy",
    DiffCategory.METADATA: "yyyyyyyyyynyy",
    DiffCategory.SELF: "yyyyyyyynynyy",
}


class _Deed(NamedTuple):
    effect: ChangeEffect
    earlier: bool = False
    via: str | None = None
    gave_name: bool = False


def _change(category: DiffCategory, *changed: str) -> ChangeRow:
    return ChangeRow(
        change_id=1,
        root="work",
        path="C:\\work\\a.txt",
        value_name=None,
        category=category,
        noise=False,
        volatile=False,
        changed=changed,
        is_registry=False,
        old_path=None,
    )


def _judged(category: DiffCategory, *deeds: _Deed, changed: tuple[str, ...] = ()) -> tuple[str, list[str]]:
    """How far *deeds* explain the change, and the effects listed."""
    verdict = Verdict.of(iter(deeds), _change(category, *changed))
    return verdict.explained.value, [deed.effect.value for deed in deeds if verdict.keeps(deed)]


def test_the_tables_cover_every_category_and_effect() -> None:
    assert set(_EXPLAINED) == set(_KEPT) == set(DiffCategory)
    assert set(_EFFECTS) == {effect.value for effect in ChangeEffect}


@pytest.mark.parametrize("position", range(len(_EFFECTS)), ids=_EFFECTS)
@pytest.mark.parametrize("category", DiffCategory)
def test_each_effect_alone(category: DiffCategory, position: int) -> None:
    effect = _EFFECTS[position]
    words = {"y": Explained.YES, "p": Explained.POSSIBLE, "n": Explained.NO}

    explained, kept = _judged(category, _Deed(ChangeEffect(effect), gave_name=True))

    assert explained == words[_EXPLAINED[category][position]]
    assert kept == ([effect] if _KEPT[category][position] == "y" else [])


@pytest.mark.parametrize("effect", ["create", "write", "delete", "rename", "link", "hive"])
def test_beside_a_writer_what_only_may_have_written_is_left_out(effect: str) -> None:
    writer = _Deed(ChangeEffect(effect), gave_name=True)
    unsure = [_Deed(ChangeEffect.WRITE_BACK), _Deed(ChangeEffect.POSSIBLE)]

    assert _judged(DiffCategory.MODIFIED, *unsure, writer)[1] == [effect]


@pytest.mark.parametrize("effect", ["metadata", "security", "child", "read", "failed"])
def test_what_writes_no_content_is_no_writer(effect: str) -> None:
    unsure = [_Deed(ChangeEffect.WRITE_BACK), _Deed(ChangeEffect.POSSIBLE)]

    explained, kept = _judged(DiffCategory.MODIFIED, _Deed(ChangeEffect(effect)), *unsure)

    assert explained == "possible"
    assert kept[-2:] == ["write_back", "possible"]


@pytest.mark.parametrize("elsewhere", [{"earlier": True}, {"via": "C:\\work\\old -> C:\\work\\new"}])
def test_a_write_to_an_earlier_file_or_through_a_move_leaves_the_mapping_listed(elsewhere: dict[str, object]) -> None:
    write = _Deed(ChangeEffect.WRITE)._replace(**elsewhere)

    # It explains the change all the same: the content may have come with it.
    assert _judged(DiffCategory.MODIFIED, write, _Deed(ChangeEffect.POSSIBLE)) == ("yes", ["write", "possible"])


@pytest.mark.parametrize("category", DiffCategory)
def test_a_link_that_gave_the_file_another_name_explains_only_metadata(category: DiffCategory) -> None:
    link, back = _Deed(ChangeEffect.LINK), _Deed(ChangeEffect.WRITE_BACK)

    of_metadata = category in {DiffCategory.METADATA, DiffCategory.SELF}

    assert _judged(category, link) == ("yes" if of_metadata else "no", ["link"])
    assert _judged(category, link, back)[1] == (["link"] if of_metadata else ["link", "write_back"])


def test_a_link_that_gave_the_file_another_name_explains_a_change_of_metadata_fields_alone() -> None:
    link = _Deed(ChangeEffect.LINK)

    assert _judged(DiffCategory.MODIFIED, link, changed=("nlink", "ctime_ns")) == ("yes", ["link"])
    assert _judged(DiffCategory.MODIFIED, link, changed=("nlink", "size")) == ("no", ["link"])


def test_a_program_that_changed_an_entry_of_a_folder_is_its_writer() -> None:
    child, back = _Deed(ChangeEffect.CHILD), _Deed(ChangeEffect.WRITE_BACK)

    assert _judged(DiffCategory.METADATA, back, child) == ("yes", ["child"])
    assert _judged(DiffCategory.MODIFIED, back, child) == ("possible", ["write_back"])


@pytest.mark.parametrize("field", ["mtime_ns", "win_attributes", "acl_hash", "nlink", NAME_FIELD])
@pytest.mark.parametrize("category", [DiffCategory.SELF, DiffCategory.MODIFIED])
def test_a_change_of_metadata_alone_is_judged_as_one(category: DiffCategory, field: str) -> None:
    child = _Deed(ChangeEffect.CHILD)

    assert _judged(category, child, changed=(field, "ctime_ns")) == ("yes", ["child"])
    assert _judged(category, child, changed=(field, "size")) == ("no", [])
