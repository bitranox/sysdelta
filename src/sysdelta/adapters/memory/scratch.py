"""The private file of a run in tests: in a folder of its own, never in the user's cache folder."""

from __future__ import annotations

import tempfile
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Generator


@contextmanager
def scratch_output_in_temp() -> Generator[Path]:
    """Give the path of a result file in a new temporary folder that is deleted when the block ends."""
    with tempfile.TemporaryDirectory(prefix="sysdelta-test-") as folder:
        yield Path(folder) / "result.sdproc"


__all__ = ["scratch_output_in_temp"]
