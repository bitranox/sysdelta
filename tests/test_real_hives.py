"""The registry walk over hives that Windows itself wrote, against what Windows read back from the same keys.

The hives in ``fixtures/registry`` are ``reg save`` copies of keys planted on a throwaway Windows 11 machine
for this test. ``expected.json`` holds what .NET's ``RegistryKey`` returned for them there. The identifiers of
that machine (the resource manager GUIDs in the header, the machine part of its SID) were overwritten.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Final

import pytest
from lib_registry import open_hive

from sysdelta.adapters.registry.walk import RegistryWalk
from sysdelta.domain.registry import RegistryKeyRecord, RegistryValueRecord

pytestmark = pytest.mark.os_agnostic

FOLDER: Final = Path(__file__).parent / "fixtures" / "registry"
KINDS: Final = {"None": 0, "String": 1, "ExpandString": 2, "Binary": 3, "DWord": 4, "MultiString": 7, "QWord": 11}

_Value = tuple[int, int, str]


def _expected(hive: str) -> dict[str, dict[str, _Value]]:
    keys = json.loads((FOLDER / "expected.json").read_text(encoding="utf-8"))[hive]
    return {
        key["path"]: {value["name"]: (KINDS[value["kind"]], value["size"], value["sha256"]) for value in key["values"]}
        for key in keys
    }


def _walked(hive: str) -> dict[str, dict[str, _Value]]:
    found: dict[str, dict[str, _Value]] = {}
    paths: dict[int, str] = {}
    with open_hive(FOLDER / f"{hive}.hiv") as opened:
        for item in RegistryWalk(keep_data_max_bytes=0).items(lambda: opened.root):
            match item:
                case RegistryKeyRecord():
                    assert item.error is None
                    paths[item.key_no] = item.path
                    found[item.path] = {}
                case RegistryValueRecord():
                    found[paths[item.key_no]][item.name] = (item.reg_type, item.size, item.data_hash.hex())
                case _:
                    pytest.fail(f"damage in a sound hive: {item}")
    return found


@pytest.mark.parametrize(("hive", "keys"), [("SOFTWARE", 1136), ("SYSTEM", 2), ("NTUSER", 2)])
def test_a_hive_windows_wrote_reads_as_windows_read_it(hive: str, keys: int) -> None:
    walked = _walked(hive)
    assert len(walked) == keys
    assert walked == _expected(hive)


def test_the_expected_hashes_are_of_the_stored_bytes() -> None:
    text = "the default value\0".encode("utf-16-le")
    assert _expected("NTUSER")["kinds"][""] == (1, len(text), hashlib.sha256(text).hexdigest())
