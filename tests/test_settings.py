"""The ``[snapshot]`` and ``[diff]`` engine settings."""

from __future__ import annotations

import pytest
from lib_layered_config import Config

from sysdelta.adapters.config.settings import (
    DiffSettings,
    RegistrySettings,
    SnapshotSettings,
    load_diff_settings,
    load_registry_settings,
    load_snapshot_settings,
)
from sysdelta.domain.errors import ConfigurationError


def _config(data: dict[str, object]) -> Config:
    return Config(data, {})


@pytest.mark.os_agnostic
def test_an_empty_configuration_gives_the_defaults() -> None:
    assert load_snapshot_settings(_config({})) == SnapshotSettings(
        hash_workers=4, batch_rows=1000, read_chunk_bytes=1048576
    )
    assert load_diff_settings(_config({})) == DiffSettings(batch_rows=1000)
    assert load_registry_settings(_config({})) == RegistrySettings(keep_data_max_bytes=65536)


@pytest.mark.os_agnostic
def test_values_come_from_their_section() -> None:
    config = _config({"snapshot": {"hash_workers": 8, "batch_rows": 50, "read_chunk_bytes": 4096}})

    settings = load_snapshot_settings(config)

    assert (settings.hash_workers, settings.batch_rows, settings.read_chunk_bytes) == (8, 50, 4096)
    assert load_diff_settings(_config({"diff": {"batch_rows": 7}})).batch_rows == 7


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    ("section", "key"),
    [
        ({"hash_workers": 0}, "hash_workers"),
        ({"hash_workers": 65}, "hash_workers"),
        ({"batch_rows": "x"}, "batch_rows"),
        ({"batch_rows": 100001}, "batch_rows"),
        ({"read_chunk_bytes": 4095}, "read_chunk_bytes"),
        ({"hash_workers": True}, "hash_workers"),
        ({"hash_workers": 2.5}, "hash_workers"),
        ({"unknown": 1}, "unknown"),
    ],
)
def test_a_bad_snapshot_value_names_its_key(section: dict[str, object], key: str) -> None:
    with pytest.raises(ConfigurationError, match=rf"^snapshot\.{key}: "):
        load_snapshot_settings(_config({"snapshot": section}))


@pytest.mark.os_agnostic
@pytest.mark.parametrize("value", [0, 1048576])
def test_the_limit_of_kept_registry_data_takes_its_whole_range(value: int) -> None:
    config = _config({"registry": {"keep_data_max_bytes": value}})
    assert load_registry_settings(config).keep_data_max_bytes == value


@pytest.mark.os_agnostic
@pytest.mark.parametrize("value", [-1, 1048577, True, "8"])
def test_a_bad_registry_value_names_its_key(value: object) -> None:
    with pytest.raises(ConfigurationError, match=r"^registry\.keep_data_max_bytes: "):
        load_registry_settings(_config({"registry": {"keep_data_max_bytes": value}}))


@pytest.mark.os_agnostic
def test_a_bad_diff_value_names_its_key() -> None:
    with pytest.raises(ConfigurationError, match=r"^diff\.batch_rows: "):
        load_diff_settings(_config({"diff": {"batch_rows": 0}}))


@pytest.mark.os_agnostic
def test_each_bad_key_gets_its_own_line() -> None:
    with pytest.raises(ConfigurationError) as caught:
        load_snapshot_settings(_config({"snapshot": {"hash_workers": 0, "batch_rows": 0}}))

    lines = str(caught.value).splitlines()
    assert [line.split(":", 1)[0] for line in lines] == ["snapshot.hash_workers", "snapshot.batch_rows"]


@pytest.mark.os_agnostic
def test_a_section_that_is_not_a_table_is_refused() -> None:
    with pytest.raises(ConfigurationError, match=r"^snapshot: must be a table"):
        load_snapshot_settings(_config({"snapshot": 3}))
