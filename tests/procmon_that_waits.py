"""Run the real ``sysdelta procmon`` up to a named point, say so on stdout and stay there until it is stopped.

Started as a program of its own: ``python procmon_that_waits.py reading|reporting DIFF LOG...``.
"""

from __future__ import annotations

import dataclasses
import itertools
import sys
import time
from functools import partial
from typing import TYPE_CHECKING, Any, NoReturn

from stopping import READY

from sysdelta.adapters.cli.main import main
from sysdelta.composition import AppServices, build_production

if TYPE_CHECKING:
    from pathlib import Path

    from sysdelta.application.models import ProcmonRequest, ProcmonResult
    from sysdelta.application.ports import Progress


def _wait(_told: object) -> NoReturn:
    print(READY, flush=True)
    while True:
        # Windows runs a handler between two steps of the program, not in the middle of a long sleep.
        time.sleep(0.01)


def _explain_and_wait(real: partial[ProcmonResult], request: ProcmonRequest, *, progress: Progress) -> ProcmonResult:
    """The real run, stopped after its first event, when the working files are open."""
    ports: Any = real.keywords["ports"]
    hours = itertools.count(step=3600)
    return real(request, ports=dataclasses.replace(ports, clock=lambda: float(next(hours))), progress=_wait)


def _open_and_wait(path: Path) -> NoReturn:
    """Stopped before the report, when the result is written."""
    _wait(path)


def _services(stage: str) -> AppServices:
    services = build_production()
    if stage == "reading":
        real: Any = services.explain_changes
        return dataclasses.replace(services, explain_changes=partial(_explain_and_wait, real))
    return dataclasses.replace(services, open_procmon_result=_open_and_wait)


if __name__ == "__main__":
    raise SystemExit(main(["procmon", *sys.argv[2:]], services_factory=partial(_services, sys.argv[1])))
