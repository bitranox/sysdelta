"""Run a real command that writes a file up to a named point, say so on stdout and stay there until it is stopped.

Started as a program of its own: ``python writer_that_waits.py writing|placing FOLDER COMMAND...``. Python's
audit events tell when the point is reached, so nothing of the program is replaced. ``writing``: the
unfinished file in FOLDER is there and is opened again. ``placing``: it is complete and gets its real name.
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

from stopping import READY

from sysdelta.adapters.cli.main import main
from sysdelta.composition import build_production

_EVENTS = {"writing": ("open", "sqlite3.connect"), "placing": ("os.link", "os.rename")}


def _wait_at(stage: str, folder: Path) -> None:
    waiting = False

    def watch(event: str, args: tuple[object, ...]) -> None:
        nonlocal waiting
        if waiting or event not in _EVENTS[stage] or ".partial" not in str(args[0]):
            return
        # Set before the listing, which raises audit events of its own.
        waiting = True
        if not list(folder.glob("*.partial")):
            waiting = False
            return
        print(READY, flush=True)
        while True:
            # Windows runs a handler between two steps of the program, not in the middle of a long sleep.
            time.sleep(0.01)

    sys.addaudithook(watch)


if __name__ == "__main__":
    _wait_at(sys.argv[1], Path(sys.argv[2]))
    raise SystemExit(main(sys.argv[3:], services_factory=build_production))
