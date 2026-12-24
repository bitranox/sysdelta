"""The ``snap`` command: take a snapshot of directory trees, the whole system or the registry.

Contents:
    * :func:`cli_snap` - parse the command line, run ``take_snapshot`` and report the result.
"""

from __future__ import annotations

import logging
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

import lib_log_rich.runtime
import rich_click as click

from sysdelta import __init__conf__
from sysdelta.adapters.config.settings import (
    RegistrySettings,
    SnapshotSettings,
    load_registry_settings,
    load_snapshot_settings,
)
from sysdelta.adapters.fs.roots import absolute_path
from sysdelta.application.models import KEEP_TEXT_MAX_BYTES, RootRequest, SnapshotRequest
from sysdelta.domain.enums import HashAlgorithm, SourceKind
from sysdelta.domain.errors import ConfigurationError, DuplicateRootLabelError, RegistrySourceError, SysdeltaError
from sysdelta.domain.paths import parse_root_argument, parse_size, safe_text

from .. import safe_console
from ..config_load import require_config
from ..constants import CLICK_CONTEXT_SETTINGS
from ..context import get_cli_context
from ..envelope import display_text, emit_failure, emit_success
from ..exit_codes import ExitCode
from ..output_path import output_path
from ..registry_options import RegistryArguments, registry_request
from ..running_programs import running_programs
from ..typed_click import option

if TYPE_CHECKING:
    from sysdelta.application.models import SnapshotResult
    from sysdelta.composition import AppServices

logger = logging.getLogger(__name__)

_COMMAND = "snap"
_KEEP_TEXT_LIMIT_TEXT = "16M"


@dataclass(frozen=True, slots=True, kw_only=True)
class _SnapArguments:
    """The command line of one ``snap`` call, as click parsed it."""

    output: str
    paths: tuple[str, ...]
    system: bool
    hash_name: str
    max_hash_size: str | None
    keep_text_under: str | None
    excludes: tuple[str, ...]
    one_file_system: bool
    ignore_case: bool | None
    signatures: bool
    force: bool
    registry: RegistryArguments


def _load_settings(ctx: click.Context) -> tuple[SnapshotSettings, RegistrySettings]:
    """The ``[snapshot]`` and ``[registry]`` settings; a configuration that did not load or is invalid exits 78."""
    config = require_config(ctx, get_cli_context(ctx))
    try:
        return load_snapshot_settings(config), load_registry_settings(config)
    except ConfigurationError as exc:
        for line in str(exc).splitlines():
            safe_console.echo(f"Error: {display_text(line)}", err=True)
        ctx.exit(ExitCode.CONFIG_ERROR)


def _size(option_name: str, text: str | None) -> int | None:
    """Parse a size option; an invalid size is a usage error naming the option."""
    if text is None:
        return None
    try:
        return parse_size(text)
    except ValueError as exc:
        raise click.UsageError(f"{option_name}: {display_text(str(exc))}") from None


def _keep_text_under(text: str | None) -> int | None:
    size = _size("--keep-text-under", text)
    if size is not None and size > KEEP_TEXT_MAX_BYTES:
        msg = f"--keep-text-under: {display_text(str(text))} is above the limit of {_KEEP_TEXT_LIMIT_TEXT}"
        raise click.UsageError(msg)
    return size


def _path_roots(paths: tuple[str, ...]) -> tuple[RootRequest, ...]:
    """The ``--path`` roots, each an existing directory, made absolute."""
    roots: list[RootRequest] = []
    for value in paths:
        label, path = parse_root_argument(value)
        # Path("") is Path("."), so an empty value (an unset shell variable) would pass the
        # directory check and snapshot the working directory.
        if not path:
            raise click.UsageError('--path "": the path is empty')
        if not Path(path).is_dir():
            raise click.UsageError(f"--path {display_text(value)}: {display_text(path)} is not a directory")
        roots.append(RootRequest(path=absolute_path(path), label=label))
    return tuple(roots)


def _system_roots(services: AppServices) -> tuple[RootRequest, ...]:
    return tuple(
        RootRequest(path=absolute_path(path), source_kind=SourceKind.LIVE) for path in services.list_system_roots()
    )


def _file_roots(arguments: _SnapArguments, services: AppServices) -> tuple[RootRequest, ...]:
    if arguments.paths and arguments.system:
        raise click.UsageError("--path and --system exclude each other")
    return _system_roots(services) if arguments.system else _path_roots(arguments.paths)


def _build_request(
    arguments: _SnapArguments, *, settings: SnapshotSettings, registry_settings: RegistrySettings, services: AppServices
) -> SnapshotRequest:
    """Check what click does not check itself and build the use case's request."""
    registry = registry_request(arguments.registry, keep_data_max_bytes=registry_settings.keep_data_max_bytes)
    if registry is None and not arguments.paths and not arguments.system:
        raise click.UsageError("give at least one of --path, --system, --registry, --hive and --windows-root")
    max_hash_size = _size("--max-hash-size", arguments.max_hash_size)
    keep_text_under = _keep_text_under(arguments.keep_text_under)
    roots = _file_roots(arguments, services)
    one_file_system = arguments.one_file_system or (arguments.system and sys.platform != "win32")
    return SnapshotRequest(
        output=output_path(arguments.output),
        roots=roots,
        tool_version=__init__conf__.version,
        hash_algorithm=HashAlgorithm(arguments.hash_name.lower()),
        max_hash_size=max_hash_size,
        keep_text_under=keep_text_under,
        excludes=arguments.excludes,
        one_file_system=one_file_system,
        ignore_case=arguments.ignore_case,
        signatures=arguments.signatures,
        system=arguments.system,
        force=arguments.force,
        hash_workers=settings.hash_workers,
        batch_rows=settings.batch_rows,
        read_chunk_bytes=settings.read_chunk_bytes,
        registry=registry,
        programs=running_programs(),
    )


def _data(result: SnapshotResult) -> dict[str, object]:
    """The ``data`` member of the ``--json`` envelope.

    ``label`` and ``os_path`` are reported in the form the store holds them (``safe_text``), the
    form ``show`` reports them in: ``RootInfo`` keeps the real path for the walk, and
    JSON writes a lone surrogate as an escape that reads back as the raw surrogate, which would
    never equal the stored text.
    """
    roots = [
        {
            "label": safe_text(summary.info.label),
            "os_path": safe_text(summary.info.os_path),
            "source_kind": summary.info.source_kind.value,
            "fs_type": summary.info.fs_type,
            "case_insensitive": summary.info.case_insensitive,
            "capabilities": sorted(capability.value for capability in summary.info.capabilities),
            "entries": summary.entries,
            "errors": summary.errors,
        }
        for summary in result.roots
    ]
    return {
        "output": safe_text(str(result.output)),
        "hash": result.hash_algorithm.value,
        "started_utc": result.started_utc,
        "finished_utc": result.finished_utc,
        "entries": sum(summary.entries for summary in result.roots),
        "errors": sum(summary.errors for summary in result.roots),
        "roots": roots,
    }


def _echo_human(result: SnapshotResult) -> None:
    safe_console.echo(f"Snapshot written: {display_text(str(result.output))}")
    for summary in result.roots:
        label = display_text(summary.info.label)
        safe_console.echo(f"  {label}: {summary.entries} entries, {summary.errors} errors")


def _run(ctx: click.Context, request: SnapshotRequest, *, services: AppServices, as_json: bool) -> None:
    """Run the use case and report its result; a failure exits 1.

    A duplicate label, and a registry that cannot be read at all, is a usage error.
    """
    try:
        result = services.take_snapshot(request)
    except (DuplicateRootLabelError, RegistrySourceError) as exc:
        raise click.UsageError(display_text(str(exc))) from None
    except (SysdeltaError, OSError) as exc:
        # INFO: the Error: line reports the failure; a WARN record would repeat it at the default level.
        logger.info("Snapshot failed", extra={"error_type": type(exc).__name__})
        emit_failure(_COMMAND, exc, (), as_json=as_json)
        ctx.exit(ExitCode.GENERAL_ERROR)
    if not as_json:
        _echo_human(result)
    emit_success(_COMMAND, _data(result), result.notices, as_json=as_json)


@click.command("snap", context_settings=CLICK_CONTEXT_SETTINGS)
@option("-o", "--output", "output", required=True, metavar="FILE", help="The snapshot file to write.")
@option(
    "--path",
    "paths",
    multiple=True,
    metavar="ROOT",
    help="A directory to snapshot, or LABEL=DIRECTORY; repeat for several roots.",
)
@option("--system", is_flag=True, default=False, help="Snapshot the whole system instead of --path roots.")
@option("--registry", "live", is_flag=True, default=False, help="Snapshot the registry of this Windows.")
@option(
    "--protected-hives",
    is_flag=True,
    default=False,
    help="With --registry, as administrator: include all of SAM and SECURITY. The snapshot then holds "
    "account password hashes.",
)
@option(
    "--hive",
    "hives",
    multiple=True,
    metavar="NAME=FILE",
    help=r"A registry hive file and the name it gets, e.g. HKLM\SOFTWARE=/mnt/c/SOFTWARE; repeatable.",
)
@option(
    "--windows-root",
    metavar="DIRECTORY",
    default=None,
    help="Snapshot the registry of a Windows that is not running: the directory that holds its Windows folder.",
)
@option(
    "--hash",
    "hash_name",
    type=click.Choice([algorithm.value for algorithm in HashAlgorithm], case_sensitive=False),
    default=HashAlgorithm.SHA256.value,
    show_default=True,
    help="The content hash; none records no hash.",
)
@option("--max-hash-size", metavar="SIZE", default=None, help="Do not hash files larger than SIZE (e.g. 100M).")
@option(
    "--keep-text-under",
    metavar="SIZE",
    default=None,
    help=f"Keep the text of UTF-8 files smaller than SIZE, hashed or not, at most {_KEEP_TEXT_LIMIT_TEXT}.",
)
@option(
    "--exclude", "excludes", multiple=True, metavar="PATTERN", help="A .gitignore-style rule for files; repeatable."
)
@option("--one-file-system", is_flag=True, default=False, help="Stay on the device of each root.")
@option(
    "--ignore-case/--no-ignore-case",
    default=None,
    help="Treat names as case-insensitive or sensitive; default: the platform's rule.",
)
@option("--signatures", is_flag=True, default=False, help="Record signature status (not available yet).")
@option("--force", is_flag=True, default=False, help="Replace an existing snapshot file.")
@option("--json", "as_json", is_flag=True, default=False, help="Print one JSON document instead of text.")
@click.pass_context
def cli_snap(
    ctx: click.Context,
    *,
    output: str,
    paths: tuple[str, ...],
    system: bool,
    live: bool,
    protected_hives: bool,
    hives: tuple[str, ...],
    windows_root: str | None,
    hash_name: str,
    max_hash_size: str | None,
    keep_text_under: str | None,
    excludes: tuple[str, ...],
    one_file_system: bool,
    ignore_case: bool | None,
    signatures: bool,
    force: bool,
    as_json: bool,
) -> None:
    """Take a snapshot of files (--path or --system), of a registry, or of both.

    Records every entry's metadata and, for regular files, a content hash, the executable
    type and optionally short text. The registry is that of the running Windows (--registry),
    of single hive files (--hive) or of a Windows that is not running (--windows-root).
    The options from --hash to --signatures concern files only. Exit codes: 0 written, 1 the file could not be written,
    2 a usage error, 78 an invalid configuration.

    \f
    Example:
        >>> from click.testing import CliRunner
        >>> from sysdelta.adapters.cli.root import cli
        >>> from sysdelta.composition import build_testing
        >>> result = CliRunner().invoke(cli, ["snap", "-o", "out.sdsnap"], obj=build_testing)
        >>> result.exit_code
        2
        >>> "--system" in result.stderr
        True
    """
    settings, registry_settings = _load_settings(ctx)
    services = get_cli_context(ctx).services
    arguments = _SnapArguments(
        output=output,
        paths=paths,
        system=system,
        hash_name=hash_name,
        max_hash_size=max_hash_size,
        keep_text_under=keep_text_under,
        excludes=excludes,
        one_file_system=one_file_system,
        ignore_case=ignore_case,
        signatures=signatures,
        force=force,
        registry=RegistryArguments(live=live, protected_hives=protected_hives, hives=hives, windows_root=windows_root),
    )
    request = _build_request(arguments, settings=settings, registry_settings=registry_settings, services=services)
    with lib_log_rich.runtime.bind(job_id="cli-snap", extra={"command": _COMMAND}):
        logger.info("Taking snapshot", extra={"roots": len(request.roots), "system": system})
        _run(ctx, request, services=services, as_json=as_json)


__all__ = ["cli_snap"]
