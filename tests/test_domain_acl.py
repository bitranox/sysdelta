"""Readable text of a POSIX ACL extended attribute value."""

from __future__ import annotations

import pytest

from sysdelta.domain.acl import POSIX_ACL_VERSION, format_posix_acl

_UNDEFINED_ID = 0xFFFFFFFF


def _acl(*entries: tuple[int, int, int], version: int = 2) -> bytes:
    body = b"".join(
        tag.to_bytes(2, "little") + perm.to_bytes(2, "little") + ident.to_bytes(4, "little")
        for tag, perm, ident in entries
    )
    return version.to_bytes(4, "little") + body


@pytest.mark.os_agnostic
def test_version_constant() -> None:
    assert POSIX_ACL_VERSION == 2


@pytest.mark.os_agnostic
def test_minimal_acl() -> None:
    raw = _acl((0x01, 6, _UNDEFINED_ID), (0x04, 4, _UNDEFINED_ID), (0x20, 4, _UNDEFINED_ID))
    assert format_posix_acl(raw) == "u::rw-,g::r--,o::r--"


@pytest.mark.os_agnostic
def test_named_user_entry() -> None:
    assert format_posix_acl(_acl((0x02, 7, 1000))) == "u:1000:rwx"


@pytest.mark.os_agnostic
def test_full_acl_keeps_stored_order() -> None:
    raw = _acl(
        (0x01, 7, _UNDEFINED_ID),
        (0x02, 5, 1000),
        (0x04, 1, _UNDEFINED_ID),
        (0x08, 2, 50),
        (0x10, 0, _UNDEFINED_ID),
        (0x20, 0, _UNDEFINED_ID),
    )
    assert format_posix_acl(raw) == "u::rwx,u:1000:r-x,g::--x,g:50:-w-,m::---,o::---"


@pytest.mark.os_agnostic
def test_header_only_is_empty_text() -> None:
    assert format_posix_acl(_acl()) == ""


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    "raw",
    [
        b"\x02\x00\x00",
        _acl((0x01, 6, 0), version=1),
        _acl((0x40, 6, 0)),
        _acl((0x01, 6, 0))[:-1],
        b"",
    ],
)
def test_malformed_values_give_none(raw: bytes) -> None:
    assert format_posix_acl(raw) is None
