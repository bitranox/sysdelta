"""Composition root wiring adapters to application ports."""

from __future__ import annotations

import functools
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING

from ..adapters.config.deploy import deploy_configuration
from ..adapters.config.display import display_config

# Configuration services
from ..adapters.config.loader import get_config, get_default_config_path

# Snapshot services
from ..adapters.fs.content import ContentReader
from ..adapters.fs.roots import describe_root, host_facts, is_inside_root, list_system_roots
from ..adapters.fs.walker import walk_files

# Logging services
from ..adapters.logging.setup import check_logging_config, init_logging

# In-memory adapters for build_testing; they import only libraries production already loads
# (docs/adr/0001-memory-adapters-in-src.md).
from ..adapters.memory import (
    check_logging_config_in_memory,
    deploy_configuration_in_memory,
    display_config_in_memory,
    get_config_in_memory,
    get_default_config_path_in_memory,
    init_logging_in_memory,
    scratch_output_in_temp,
)
from ..adapters.procmon.logs import open_logs
from ..adapters.registry.reading import open_registry
from ..adapters.store.changes import open_changes
from ..adapters.store.diff import diff_snapshots
from ..adapters.store.export import export_store
from ..adapters.store.procmon import open_trace, write_procmon
from ..adapters.store.scratch import scratch_output
from ..adapters.store.snapshot import create_snapshot
from ..adapters.store.view import open_procmon_result, open_store
from ..application.procmon import ProcmonPorts, explain_changes
from ..application.snapshot import SnapshotPorts, take_snapshot

# Static conformance assertions - pyright verifies that each adapter function
# structurally satisfies its corresponding Protocol at type-check time.
if TYPE_CHECKING:
    from ..application.ports import (
        CheckLoggingConfig,
        DeployConfiguration,
        DiffSnapshots,
        DisplayConfig,
        ExplainChanges,
        ExportStore,
        GetConfig,
        GetDefaultConfigPath,
        InitLogging,
        IsInsideRoot,
        ListSystemRoots,
        OpenProcmonResult,
        OpenStore,
        ScratchOutput,
        TakeSnapshot,
    )

    _assert_list_system_roots: ListSystemRoots = list_system_roots
    _assert_is_inside_root: IsInsideRoot = is_inside_root
    _assert_diff_snapshots: DiffSnapshots = diff_snapshots
    _assert_open_store: OpenStore = open_store
    _assert_open_procmon_result: OpenProcmonResult = open_procmon_result
    _assert_scratch_output: ScratchOutput = scratch_output
    _assert_export_store: ExportStore = export_store
    _assert_get_config: GetConfig = get_config
    _assert_get_default_config_path: GetDefaultConfigPath = get_default_config_path
    _assert_deploy_configuration: DeployConfiguration = deploy_configuration
    _assert_display_config: DisplayConfig = display_config
    _assert_init_logging: InitLogging = init_logging
    _assert_check_logging_config: CheckLoggingConfig = check_logging_config


@dataclass(frozen=True, slots=True)
class AppServices:
    """Frozen container holding all application port implementations."""

    get_config: GetConfig
    get_default_config_path: GetDefaultConfigPath
    deploy_configuration: DeployConfiguration
    display_config: DisplayConfig
    init_logging: InitLogging
    check_logging_config: CheckLoggingConfig
    take_snapshot: TakeSnapshot
    list_system_roots: ListSystemRoots
    diff_snapshots: DiffSnapshots
    open_store: OpenStore
    export_store: ExportStore
    explain_changes: ExplainChanges
    open_procmon_result: OpenProcmonResult
    scratch_output: ScratchOutput


def _snapshot_use_case() -> TakeSnapshot:
    """``take_snapshot`` bound to the real filesystem and store adapters.

    The testing services use it too: the use case is exercised end to end on ``tmp_path``
    trees, and there is no in-memory filesystem worth faking.
    """
    ports = SnapshotPorts(
        describe_root=describe_root,
        walk_files=walk_files,
        content_reader=ContentReader,
        create_snapshot=create_snapshot,
        host_facts=host_facts,
        is_inside_root=is_inside_root,
        open_registry=open_registry,
    )
    return functools.partial(take_snapshot, ports=ports)


def _procmon_use_case() -> ExplainChanges:
    """``explain_changes`` bound to the real log readers and stores; the testing services use it too."""
    ports = ProcmonPorts(
        open_changes=open_changes,
        open_logs=open_logs,
        open_trace=open_trace,
        write_result=write_procmon,
        clock=time.monotonic,
    )
    return functools.partial(explain_changes, ports=ports)


def build_production() -> AppServices:
    """Wire production adapters into an AppServices container."""
    return AppServices(
        get_config=get_config,
        get_default_config_path=get_default_config_path,
        deploy_configuration=deploy_configuration,
        display_config=display_config,
        init_logging=init_logging,
        check_logging_config=check_logging_config,
        take_snapshot=_snapshot_use_case(),
        list_system_roots=list_system_roots,
        diff_snapshots=diff_snapshots,
        open_store=open_store,
        export_store=export_store,
        explain_changes=_procmon_use_case(),
        open_procmon_result=open_procmon_result,
        scratch_output=scratch_output,
    )


def build_testing() -> AppServices:
    """Wire in-memory adapters into an AppServices container.

    Returns:
        AppServices container with in-memory adapters.
    """
    return AppServices(
        get_config=get_config_in_memory,
        get_default_config_path=get_default_config_path_in_memory,
        deploy_configuration=deploy_configuration_in_memory,
        display_config=display_config_in_memory,
        init_logging=init_logging_in_memory,
        check_logging_config=check_logging_config_in_memory,
        take_snapshot=_snapshot_use_case(),
        list_system_roots=list_system_roots,
        diff_snapshots=diff_snapshots,
        open_store=open_store,
        export_store=export_store,
        explain_changes=_procmon_use_case(),
        open_procmon_result=open_procmon_result,
        scratch_output=scratch_output_in_temp,
    )


__all__ = [
    "AppServices",
    "build_production",
    "build_testing",
    "check_logging_config",
    "deploy_configuration",
    "display_config",
    "get_config",
    "get_default_config_path",
    "init_logging",
]
