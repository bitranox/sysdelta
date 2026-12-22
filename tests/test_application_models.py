"""Checks the application data classes make on the values they are built with."""

from __future__ import annotations

import pytest

from sysdelta.application.models import ContentPlan


@pytest.mark.os_agnostic
@pytest.mark.parametrize("chunk_bytes", [0, -1])
def test_content_plan_refuses_a_chunk_size_below_one(chunk_bytes: int) -> None:
    """A read of 0 bytes returns nothing, so every file would be hashed as if it were empty."""
    with pytest.raises(ValueError, match=f"chunk_bytes must be at least 1, got {chunk_bytes}"):
        ContentPlan(chunk_bytes=chunk_bytes)


@pytest.mark.os_agnostic
def test_content_plan_accepts_a_one_byte_chunk() -> None:
    assert ContentPlan(chunk_bytes=1).chunk_bytes == 1
