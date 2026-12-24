"""The engine settings of ``snap`` and ``diff``: the ``[snapshot]``, ``[registry]`` and ``[diff]`` sections.

Values are validated strictly: an integer setting takes an integer only, never a string, a
float or a boolean (``true`` would otherwise count as 1). The dotenv and environment layers
already turn an unquoted number into an integer, so a quoted ``"8"`` is refused rather than
guessed at.

Example:
    >>> from lib_layered_config import Config
    >>> load_snapshot_settings(Config({"snapshot": {"hash_workers": 2}}, {})).hash_workers
    2
    >>> load_diff_settings(Config({"diff": {"batch_rows": 0}}, {}))
    Traceback (most recent call last):
    ...
    sysdelta.domain.errors.ConfigurationError: diff.batch_rows: Input should be greater than or equal to 1
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, TypeVar, cast

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from ...application.models import KEEP_REGISTRY_DATA_MAX_BYTES
from ...domain.errors import ConfigurationError

if TYPE_CHECKING:
    from lib_layered_config import Config
    from pydantic_core import ErrorDetails


class SnapshotSettings(BaseModel):
    """The ``[snapshot]`` section.

    Attributes:
        hash_workers: Threads reading file content.
        batch_rows: The most entries written to the store in one batch.
        read_chunk_bytes: How many bytes one read of a file takes.
    """

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    hash_workers: int = Field(default=4, ge=1, le=64)
    batch_rows: int = Field(default=1000, ge=1, le=100000)
    read_chunk_bytes: int = Field(default=1048576, ge=4096, le=67108864)


class RegistrySettings(BaseModel):
    """The ``[registry]`` section.

    Attributes:
        keep_data_max_bytes: Larger value data is stored as its size and hash only.
    """

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    keep_data_max_bytes: int = Field(default=KEEP_REGISTRY_DATA_MAX_BYTES, ge=0, le=1048576)


class DiffSettings(BaseModel):
    """The ``[diff]`` section.

    Attributes:
        batch_rows: The most rows written to the store in one batch.
    """

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    batch_rows: int = Field(default=1000, ge=1, le=100000)


def _line(section: str, item: ErrorDetails) -> str:
    """``<section>.<key>: <reason>`` for one pydantic error; the refused value is never repeated."""
    key = ".".join(str(part) for part in item["loc"])
    where = f"{section}.{key}" if key else section
    return f"{where}: {item['msg']}"


def _section(config: Config, name: str) -> Mapping[str, object]:
    """The section ``name`` of ``config``; empty when it is missing."""
    value: object = config.as_dict().get(name, {})
    if not isinstance(value, Mapping):
        msg = f"{name}: must be a table of settings"
        raise ConfigurationError(msg)
    # The configuration is TOML or flat key/value text, so a table's keys are strings.
    return cast("Mapping[str, object]", value)


_SettingsT = TypeVar("_SettingsT", bound=BaseModel)


def _load(model: type[_SettingsT], config: Config, name: str) -> _SettingsT:
    section = _section(config, name)
    try:
        return model.model_validate(dict(section))
    except ValidationError as exc:
        lines = [_line(name, item) for item in exc.errors()]
        raise ConfigurationError("\n".join(lines)) from None


def load_snapshot_settings(config: Config) -> SnapshotSettings:
    """Read and validate the ``[snapshot]`` section of ``config``.

    Args:
        config: The loaded configuration.

    Returns:
        The settings; a missing section gives the defaults.

    Raises:
        ConfigurationError: A value is invalid or a key is unknown; one line per problem,
            ``snapshot.<key>: <reason>``.
    """
    return _load(SnapshotSettings, config, "snapshot")


def load_registry_settings(config: Config) -> RegistrySettings:
    """Read and validate the ``[registry]`` section of ``config``.

    Args:
        config: The loaded configuration.

    Returns:
        The settings; a missing section gives the defaults.

    Raises:
        ConfigurationError: A value is invalid or a key is unknown; one line per problem,
            ``registry.<key>: <reason>``.
    """
    return _load(RegistrySettings, config, "registry")


def load_diff_settings(config: Config) -> DiffSettings:
    """Read and validate the ``[diff]`` section of ``config``.

    Args:
        config: The loaded configuration.

    Returns:
        The settings; a missing section gives the defaults.

    Raises:
        ConfigurationError: A value is invalid or a key is unknown; one line per problem,
            ``diff.<key>: <reason>``.
    """
    return _load(DiffSettings, config, "diff")


__all__ = [
    "DiffSettings",
    "RegistrySettings",
    "SnapshotSettings",
    "load_diff_settings",
    "load_registry_settings",
    "load_snapshot_settings",
]
