"""Run ``sysdelta procmon`` with a result that is written already, so that only its report is measured.

Started as a program of its own: ``python procmon_ready_result.py RESULT DIFF LOG [OPTION...]``.
"""

from __future__ import annotations

import dataclasses
import shutil
import sys

from sysdelta.adapters.cli.main import main
from sysdelta.application.models import EventCounts, ProcmonRequest, ProcmonResult
from sysdelta.composition import AppServices, build_production


def _services() -> AppServices:
    def explain(request: ProcmonRequest, **_ports: object) -> ProcmonResult:
        shutil.copyfile(sys.argv[1], request.output)
        events = EventCounts(**dict.fromkeys((field.name for field in dataclasses.fields(EventCounts)), 0))
        return ProcmonResult(
            output=request.output, changes=1, causes=0, user_sid=None, events=events, tally={}, notices=()
        )

    return dataclasses.replace(build_production(), explain_changes=explain)


if __name__ == "__main__":
    raise SystemExit(main(["procmon", *sys.argv[2:]], services_factory=_services))
