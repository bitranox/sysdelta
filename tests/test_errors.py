"""Domain error types: instantiation and message preservation."""

from __future__ import annotations

import pytest

from sysdelta.domain.errors import ConfigurationError


@pytest.mark.os_agnostic
def test_configuration_error_preserves_message() -> None:
    """Instantiation stores the message for display."""
    exc = ConfigurationError("No snapshot directory configured")
    assert str(exc) == "No snapshot directory configured"
