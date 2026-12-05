"""Domain-specific exceptions for typed error handling at boundaries."""

from __future__ import annotations


class ConfigurationError(Exception):
    """Missing, invalid, or incomplete configuration.

    Raised when required configuration values are absent, malformed, or
    logically inconsistent. Typically caught at CLI boundaries to provide
    user-friendly error messages.

    Example:
        >>> from sysdelta.domain.errors import ConfigurationError
        >>> err = ConfigurationError("No snapshot directory configured")
        >>> str(err)
        'No snapshot directory configured'
    """


class SysdeltaError(Exception):
    """Base of the operational errors of snapshot, diff, show and export.

    A command reports any of its subclasses as an operational failure (exit code 1).

    Example:
        >>> issubclass(StoreAccessError, SysdeltaError)
        True
    """


class OutputExistsError(SysdeltaError):
    """The output file exists and ``--force`` was not given."""


class StoreFormatError(SysdeltaError):
    """A file is not a SQLite database, not a sysdelta store, or the wrong kind of store."""


class SchemaVersionError(StoreFormatError):
    """The store's schema version is not supported by this release."""


class StoreAccessError(SysdeltaError):
    """A store file cannot be created, opened or read.

    It wraps a ``sqlite3.Error`` as ``__cause__``, except for an output path that is a directory.
    """


class RootMismatchError(SysdeltaError):
    """Two snapshots hold the same root label with different case sensitivity."""


class DuplicateRootLabelError(SysdeltaError):
    """Two roots of one snapshot request have the same label."""


__all__ = [
    "ConfigurationError",
    "DuplicateRootLabelError",
    "OutputExistsError",
    "RootMismatchError",
    "SchemaVersionError",
    "StoreAccessError",
    "StoreFormatError",
    "SysdeltaError",
]
