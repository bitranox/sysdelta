"""Which hives a snapshot reads, under which names, and what it warns about."""

from __future__ import annotations

import os
import sys
from contextlib import contextmanager
from typing import TYPE_CHECKING

import pytest
from changing_key import ChangingKey
from hive_builder import HiveBuilder, K, V
from lib_registry import open_hive

from sysdelta.adapters.registry.reading import open_registry
from sysdelta.application.models import HiveRequest, RegistryRequest
from sysdelta.domain.enums import SourceKind
from sysdelta.domain.errors import RegistrySourceError
from sysdelta.domain.registry import RegistryKeyFailure, RegistryKeyRecord, RegistryValueRecord

if TYPE_CHECKING:
    from collections.abc import Callable, Generator, Mapping
    from pathlib import Path

    from sysdelta.adapters.registry.walk import ReadableKey
    from sysdelta.application.ports import OpenRegistry, RegistryReading

pytestmark = pytest.mark.os_agnostic

LINK = V("SymbolicLinkValue", "\\Registry\\User\\.DEFAULT".encode("utf-16-le"), 6)
SID = "S-1-5-21-1-2-3-1001"


def _write(path: Path, tree: K) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(HiveBuilder().build(tree).data)
    return path


def _text(text: str) -> bytes:
    return (text + "\0").encode("utf-16-le")


def _keys(reading: RegistryReading) -> dict[str, list[str]]:
    """Return the key paths each root yields."""
    return {
        root.label: [item.path for item in reading.walk(root) if isinstance(item, RegistryKeyRecord)]
        for root in reading.roots
    }


def _codes(reading: RegistryReading) -> list[str]:
    return [notice.code.value for notice in reading.notices]


def test_the_opener_fits_its_port() -> None:
    port: OpenRegistry = open_registry
    assert callable(port)


def test_a_hive_file_is_a_root_under_the_name_given(tmp_path: Path) -> None:
    path = _write(tmp_path / "a.hiv", K("ROOT", subkeys=[K("Sub")]))
    request = RegistryRequest(hives=(HiveRequest(label="mine", path=str(path)),))
    with open_registry(request) as reading:
        (root,) = reading.roots
        assert (root.label, root.source_kind, root.os_path) == ("mine", SourceKind.HIVE, str(path))
        assert root.case_insensitive
        assert _keys(reading) == {"mine": ["", "Sub"]}
        assert reading.notices == ()


@pytest.mark.parametrize("content", [None, b"no hive at all"])
def test_a_named_file_that_is_no_hive_is_refused(tmp_path: Path, content: bytes | None) -> None:
    path = tmp_path / "bad.hiv"
    if content is not None:
        path.write_bytes(content)
    request = RegistryRequest(hives=(HiveRequest(label="mine", path=str(path)),))
    with pytest.raises(RegistrySourceError, match=r"cannot read the hive .*bad\.hiv"), open_registry(request):
        pass


def test_a_hive_whose_last_write_did_not_finish_is_read_with_a_warning(tmp_path: Path) -> None:
    image = HiveBuilder().build(K("ROOT"))
    image.put(4, "<I", image.get(4) + 1)
    image.seal()
    path = tmp_path / "dirty.hiv"
    path.write_bytes(image.data)
    with open_registry(RegistryRequest(hives=(HiveRequest(label="mine", path=str(path)),))) as reading:
        assert _keys(reading) == {"mine": [""]}
        (notice,) = reading.notices
    assert notice.code.value == "hive_not_recovered"
    assert "newest changes can be missing" in notice.message


def test_damage_is_warned_about_once_with_its_count(tmp_path: Path) -> None:
    image = HiveBuilder().build(K("ROOT", values=[V(f"v{number}", b"1") for number in range(5)]))
    for number in range(4):
        image.put(image.values["", f"v{number}"], "<2s", b"??")
    path = tmp_path / "damaged.hiv"
    path.write_bytes(image.data)
    with open_registry(RegistryRequest(hives=(HiveRequest(label="mine", path=str(path)),))) as reading:
        items = list(reading.walk(reading.roots[0]))
        (notice,) = reading.notices
    assert [type(item) for item in items] == [RegistryKeyRecord, RegistryKeyFailure, RegistryValueRecord]
    assert notice.message.startswith("mine: left out 4 damaged records: ")
    assert notice.message.count(";") == 2


def _windows(tmp_path: Path) -> Path:
    """Build a Windows folder whose names have another case than usual, as on a mounted disk."""
    root = tmp_path / "mnt"
    config = root / "WINDOWS" / "system32" / "Config"
    profiles = K(
        "ProfileList",
        subkeys=[
            K(f"{SID}.bak", values=[V("ProfileImagePath", _text("C:\\Users\\Bob"), 2)]),
            K(SID, values=[V("ProfileImagePath", _text("C:\\Users\\Bob"), 2)]),
            K("S-1-5-19", values=[V("ProfileImagePath", _text("%systemroot%\\ServiceProfiles\\LocalService"), 2)]),
            K("S-1-5-99"),
        ],
    )
    software = K(
        "ROOT", subkeys=[K("Microsoft", subkeys=[K("Windows NT", subkeys=[K("CurrentVersion", subkeys=[profiles])])])]
    )
    _write(config / "software", software)
    for name in ("SYSTEM", "SAM", "SECURITY", "DEFAULT"):
        _write(config / name, K("ROOT", subkeys=[K(name)]))
    _write(root / "Users" / "bob" / "ntuser.dat", K("ROOT"))
    _write(root / "Users" / "bob" / "AppData" / "Local" / "Microsoft" / "Windows" / "UsrClass.dat", K("ROOT"))
    _write(root / "Users" / "Default" / "NTUSER.DAT", K("ROOT"))
    (root / "Users" / "Public").mkdir()
    (root / "Users" / "desktop.ini").write_text("x")
    _write(root / "WINDOWS" / "ServiceProfiles" / "LocalService" / "NTUSER.DAT", K("ROOT"))
    return root


def test_a_windows_folder_gives_the_names_of_the_running_registry(tmp_path: Path) -> None:
    with open_registry(RegistryRequest(windows_root=str(_windows(tmp_path)))) as reading:
        assert [root.label for root in reading.roots] == [
            "HKLM\\SOFTWARE",
            "HKLM\\SYSTEM",
            "HKLM\\SAM",
            "HKLM\\SECURITY",
            "HKU\\.DEFAULT",
            "HKU\\Default",
            f"HKU\\{SID}",
            f"HKU\\{SID}_Classes",
            "HKU\\S-1-5-19",
        ]
        assert _keys(reading)["HKLM\\SYSTEM"] == ["", "SYSTEM"]
        assert _codes(reading) == ["protected_hives"]


def test_a_missing_or_broken_hive_of_a_windows_folder_is_a_warning(tmp_path: Path) -> None:
    root = _windows(tmp_path)
    config = root / "WINDOWS" / "system32" / "Config"
    (config / "SAM").unlink()
    (config / "SECURITY").write_bytes(b"broken")
    (config / "software").write_bytes(b"broken")
    with open_registry(RegistryRequest(windows_root=str(root))) as reading:
        labels = [found.label for found in reading.roots]
        assert _codes(reading) == ["hive_missing"] * 3
    assert "HKU\\bob" in labels
    assert not {"HKLM\\SAM", "HKLM\\SECURITY", "HKLM\\SOFTWARE"} & set(labels)


def test_a_windows_folder_without_one_readable_hive_is_refused(tmp_path: Path) -> None:
    config = tmp_path / "Windows" / "System32" / "config"
    config.mkdir(parents=True)
    (config / "SOFTWARE").write_bytes(b"broken")
    with (
        pytest.raises(
            RegistrySourceError, match=r"no hive could be read in .*: HKLM\\SOFTWARE: cannot read .*SOFTWARE"
        ),
        open_registry(RegistryRequest(windows_root=str(tmp_path))),
    ):
        pass


@pytest.mark.skipif(sys.platform == "win32", reason="making a symlink needs a right there")
@pytest.mark.parametrize(
    ("link", "label"),
    [
        ("WINDOWS/system32/Config/SAM", "HKLM\\SAM"),
        ("Users", "HKU"),
        ("Users/bob/ntuser.dat", f"HKU\\{SID}"),
        ("Users/bob/AppData", f"HKU\\{SID}_Classes"),
    ],
)
def test_a_link_in_a_foreign_windows_is_never_followed(tmp_path: Path, link: str, label: str) -> None:
    root = _windows(tmp_path)
    outside = tmp_path / "outside"
    (root / link).rename(outside)
    (root / link).symlink_to(outside)
    with open_registry(RegistryRequest(windows_root=str(root))) as reading:
        assert label not in {found.label for found in reading.roots}
        messages = [notice.message for notice in reading.notices if notice.code.value == "hive_missing"]
    assert len(messages) == 1
    assert messages[0].startswith(f"{label}: ")
    assert messages[0].endswith("is a link, which is not followed")


@pytest.mark.skipif(sys.platform == "win32", reason="making a symlink needs a right there")
def test_a_windows_folder_that_is_a_link_is_refused(tmp_path: Path) -> None:
    root = _windows(tmp_path)
    other = tmp_path / "other"
    other.mkdir()
    (other / "Windows").symlink_to(root / "WINDOWS")
    with pytest.raises(RegistrySourceError, match="is a link"), open_registry(RegistryRequest(windows_root=str(other))):
        pass


def test_a_folder_in_the_place_of_a_hive_is_a_warning(tmp_path: Path) -> None:
    root = _windows(tmp_path)
    sam = root / "WINDOWS" / "system32" / "Config" / "SAM"
    sam.unlink()
    sam.mkdir()
    with open_registry(RegistryRequest(windows_root=str(root))) as reading:
        assert reading.notices[0].message.endswith("is not a file")


@pytest.mark.skipif(sys.platform == "win32" or os.geteuid() == 0, reason="needs a folder its owner cannot read")
def test_a_user_folder_that_cannot_be_read_is_a_warning(tmp_path: Path) -> None:
    root = _windows(tmp_path)
    bob = root / "Users" / "bob"
    bob.chmod(0)
    try:
        with open_registry(RegistryRequest(windows_root=str(root))) as reading:
            messages = [notice.message for notice in reading.notices if notice.code.value == "hive_missing"]
    finally:
        bob.chmod(0o755)
    assert len(messages) == 2
    assert all("cannot read" in message for message in messages)


def test_two_folders_of_one_user_are_a_warning_not_the_end(tmp_path: Path) -> None:
    root = _windows(tmp_path)
    _write(root / "Users" / SID / "NTUSER.DAT", K("ROOT", subkeys=[K("Second")]))
    with open_registry(RegistryRequest(windows_root=str(root))) as reading:
        assert _codes(reading) == ["hive_missing", "protected_hives"]
        assert f"HKU\\{SID}" in {found.label for found in reading.roots}


def test_a_folder_without_windows_is_refused(tmp_path: Path) -> None:
    with (
        pytest.raises(RegistrySourceError, match="no Windows installation"),
        open_registry(RegistryRequest(windows_root=str(tmp_path))),
    ):
        pass


@contextmanager
def _live(tmp_path: Path) -> Generator[dict[str, ReadableKey]]:
    """Two hives that stand for the top keys of a running registry."""
    machine = K(
        "M", values=[V("Own", b"1")], subkeys=[K("sam", subkeys=[K("Live")]), K("SOFTWARE", subkeys=[K("Vendor")])]
    )
    users = K(
        "U", subkeys=[K(".DEFAULT"), K("S-1-5-18", values=[LINK]), K(SID, subkeys=[K("Console")]), K(f"{SID}_Classes")]
    )
    with open_hive(_write(tmp_path / "m", machine)) as hklm, open_hive(_write(tmp_path / "u", users)) as hku:
        yield {"HKLM": hklm.root, "HKU": hku.root}


class _Kept:
    """A top key whose hive outlives it: closing it closes nothing."""

    def __init__(self, key: ReadableKey) -> None:
        self.info, self.subkeys, self.values, self.open_subkey = key.info, key.subkeys, key.values, key.open_subkey

    def close(self) -> None:
        """Leave the hive open."""


def test_the_running_registry_has_one_root_per_hive_and_no_link(tmp_path: Path) -> None:
    with (
        _live(tmp_path) as tops,
        open_registry(RegistryRequest(live=True), open_live_key=lambda top: _Kept(tops[top])) as reading,
    ):
        assert {root.source_kind for root in reading.roots} == {SourceKind.REGISTRY}
        assert _keys(reading) == {
            "HKLM": [""],
            "HKLM\\SAM": ["", "Live"],
            "HKLM\\SOFTWARE": ["", "Vendor"],
            "HKU\\.DEFAULT": [""],
            f"HKU\\{SID}": ["", "Console"],
            f"HKU\\{SID}_Classes": [""],
        }
        assert reading.notices == ()


def test_a_key_deleted_during_the_reading_hides_no_other_key() -> None:
    subkeys = ["A", "B", "C"]
    trees = {"HKLM": {"": ["SOFTWARE"], "\\SOFTWARE": subkeys}, "HKU": {"": list[str]()}}
    changes: dict[str, Callable[[], None]] = {"\\SOFTWARE\\B": lambda: subkeys.remove("A")}
    with open_registry(
        RegistryRequest(live=True), open_live_key=lambda top: ChangingKey(trees[top], "", changes)
    ) as reading:
        assert _keys(reading)["HKLM\\SOFTWARE"] == ["", "A", "B", "C"]
    assert subkeys == ["B", "C"]


def test_protected_hives_are_read_from_their_copies(tmp_path: Path) -> None:
    copy = _write(tmp_path / "copy", K("ROOT", subkeys=[K("Saved")]))

    @contextmanager
    def save() -> Generator[Mapping[str, Path]]:
        yield {"SAM": copy}
        copy.unlink()

    request = RegistryRequest(live=True, protected_hives=True)
    with (
        _live(tmp_path) as tops,
        open_registry(request, open_live_key=lambda top: _Kept(tops[top]), save_protected=save) as reading,
    ):
        assert _keys(reading)["HKLM\\SAM"] == ["", "Saved"]
        assert _codes(reading) == ["protected_hives"]
    assert not copy.exists()


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has a running registry")
def test_the_running_registry_is_refused_elsewhere() -> None:
    with (
        pytest.raises(RegistrySourceError, match="--hive or --windows-root"),
        open_registry(RegistryRequest(live=True)),
    ):
        pass
