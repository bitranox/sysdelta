"""CLI command implementations.

Collects all subcommand functions and re-exports them for registration
with the root CLI group.

Contents:
    * Info commands from :mod:`.info`
    * Config commands from :mod:`.config`
    * Logging commands from :mod:`.logging`
    * The snapshot command from :mod:`.snap`
    * The diff command from :mod:`.diff`
    * The show command from :mod:`.show`
    * The export command from :mod:`.export`
    * The procmon command from :mod:`.procmon`
"""

from __future__ import annotations

from .config import cli_config, cli_config_deploy, cli_config_generate_examples
from .diff import cli_diff
from .export import cli_export
from .info import cli_fail, cli_hello, cli_info
from .logging import cli_logdemo
from .procmon import cli_procmon
from .show import cli_show
from .snap import cli_snap

__all__ = [
    "cli_config",
    "cli_config_deploy",
    "cli_config_generate_examples",
    "cli_diff",
    "cli_export",
    "cli_fail",
    "cli_hello",
    "cli_info",
    "cli_logdemo",
    "cli_procmon",
    "cli_show",
    "cli_snap",
]
