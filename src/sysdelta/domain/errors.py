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
    """A store, export or log file cannot be created, opened, read, written or put in place.

    ``__cause__`` holds what failed underneath: a ``sqlite3.Error`` from the database, an
    ``OSError`` from the filesystem (inspecting the output path, creating the partial file,
    renaming it into place, writing an export; a missing output directory gives
    ``FileNotFoundError``), or an ``OverflowError`` for an integer beyond 64 bits in a record.
    A refusal decided without a failing call has no cause: an output that is a directory or not a
    regular file, a log that is not a regular file, an output that is the same file as a source,
    no free partial-file name, or a
    snapshot writer used after it was closed or with a root it never added.
    """


class RootMismatchError(SysdeltaError):
    """Two snapshots hold the same root label with different case sensitivity."""


class DuplicateRootLabelError(SysdeltaError):
    """Two roots of one snapshot request have the same label."""


class RegistrySourceError(SysdeltaError):
    """The registry source a snapshot was asked for cannot be read: not Windows, no hive file, not enough rights."""


class LogFormatError(SysdeltaError):
    """A Process Monitor log is damaged, or is none, or was saved in a form that is not read.

    The message names the file and says what to do.
    """


class LogSelectionError(SysdeltaError):
    """The Process Monitor logs given together cannot be read as one recording.

    They are of different kinds, so their order cannot be told, or one file was given twice. The command
    reports it as a usage error.
    """


__all__ = [
    "ConfigurationError",
    "DuplicateRootLabelError",
    "LogFormatError",
    "LogSelectionError",
    "OutputExistsError",
    "RegistrySourceError",
    "RootMismatchError",
    "SchemaVersionError",
    "StoreAccessError",
    "StoreFormatError",
    "SysdeltaError",
]
