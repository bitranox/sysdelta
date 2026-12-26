"""In-memory adapter implementations for testing.

Provides lightweight implementations of all application ports that operate
entirely in memory -- no filesystem, and logging to a quiet lib_log_rich
runtime with no system sinks (the commands bind against a live runtime).

Contents:
    * :mod:`.config` - In-memory configuration adapters
    * :mod:`.logging` - In-memory logging adapter
    * :mod:`.scratch` - The private file of a run, away from the user's cache folder
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from .config import (
    deploy_configuration_in_memory,
    display_config_in_memory,
    get_config_in_memory,
    get_default_config_path_in_memory,
)
from .logging import check_logging_config_in_memory, init_logging_in_memory
from .scratch import scratch_output_in_temp

# Static conformance assertions
if TYPE_CHECKING:
    from sysdelta.application.ports import (
        CheckLoggingConfig,
        GetConfig,
        GetDefaultConfigPath,
        InitLogging,
        ScratchOutput,
    )

    _assert_get_config: GetConfig = get_config_in_memory
    _assert_get_default_config_path: GetDefaultConfigPath = get_default_config_path_in_memory
    _assert_init_logging: InitLogging = init_logging_in_memory
    _assert_check_logging_config: CheckLoggingConfig = check_logging_config_in_memory
    _assert_scratch_output: ScratchOutput = scratch_output_in_temp

__all__ = [
    "check_logging_config_in_memory",
    "deploy_configuration_in_memory",
    "display_config_in_memory",
    "get_config_in_memory",
    "get_default_config_path_in_memory",
    "init_logging_in_memory",
    "scratch_output_in_temp",
]
