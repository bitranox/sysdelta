"""Type-safe domain enums: CLI choices and the snapshot and diff vocabulary.

The vocabulary enums are :class:`enum.StrEnum`, so a member's string form is its value on
every Python version. Their values are written to snapshot and diff stores and to JSON
output, so a value never changes once released; declaration order is the reporting order.
"""

from __future__ import annotations

from enum import Enum, StrEnum


class OutputFormat(str, Enum):
    """Output format options for configuration display.

    Defines valid output format choices for the config command.
    Inherits from str to allow direct string comparison and Click integration.

    Attributes:
        HUMAN: Human-readable TOML-like output format.
        JSON: Machine-readable JSON output format.

    Example:
        >>> OutputFormat.HUMAN.value
        'human'
        >>> OutputFormat.JSON == "json"
        True
    """

    HUMAN = "human"
    JSON = "json"


class DeployTarget(str, Enum):
    """Configuration deployment target layers.

    Defines valid target layers for configuration file deployment.
    Inherits from str to allow direct string comparison and Click integration.

    Attributes:
        APP: System-wide application configuration (requires privileges).
        HOST: System-wide host-specific configuration (requires privileges).
        USER: User-specific configuration (~/.config on Linux).

    Example:
        >>> DeployTarget.USER.value
        'user'
        >>> DeployTarget.APP == "app"
        True
    """

    APP = "app"
    HOST = "host"
    USER = "user"


class EntryKind(StrEnum):
    """Kind of a filesystem entry recorded in a snapshot.

    Attributes:
        FILE: A regular file.
        DIR: A directory.
        SYMLINK: A symbolic link (recorded, never followed).
        OTHER: Anything else: device, FIFO, socket.

    Example:
        >>> str(EntryKind.SYMLINK)
        'symlink'
    """

    FILE = "file"
    DIR = "dir"
    SYMLINK = "symlink"
    OTHER = "other"


class HashAlgorithm(StrEnum):
    """Content hash algorithm a snapshot was taken with.

    Attributes:
        SHA256: SHA-256 from the standard library.
        XXH3: The non-cryptographic XXH3 128-bit hash.
        BLAKE3: The BLAKE3 hash.
        NONE: Content hashing disabled.

    Example:
        >>> HashAlgorithm("xxh3") is HashAlgorithm.XXH3
        True
    """

    SHA256 = "sha256"
    XXH3 = "xxh3"
    BLAKE3 = "blake3"
    NONE = "none"


class HashState(StrEnum):
    """Why an entry does or does not carry a content hash.

    Attributes:
        HASHED: The content was read and hashed.
        DISABLED: Hashing was switched off for the snapshot.
        SKIPPED_SIZE: The file is larger than the configured hash size limit.
        NOT_APPLICABLE: The entry has no content to hash (directory, symlink, other).
        ERROR: Reading the content failed.

    Example:
        >>> HashState.SKIPPED_SIZE.value
        'skipped_size'
    """

    HASHED = "hashed"
    DISABLED = "disabled"
    SKIPPED_SIZE = "skipped_size"
    NOT_APPLICABLE = "not_applicable"
    ERROR = "error"


class SourceKind(StrEnum):
    """Where the entries of a snapshot root were read from.

    Attributes:
        LIVE: The running system the tool executes on.
        PATH: A directory tree named by path (for example a mounted image).
        REGISTRY: One hive of the running Windows registry.
        HIVE: A registry hive file.

    Example:
        >>> SourceKind.LIVE.value
        'live'
    """

    LIVE = "live"
    PATH = "path"
    REGISTRY = "registry"
    HIVE = "hive"

    @property
    def is_registry(self) -> bool:
        """Whether the root holds registry keys and values instead of files.

        Example:
            >>> SourceKind.HIVE.is_registry, SourceKind.PATH.is_registry
            (True, False)
        """
        return self in (SourceKind.REGISTRY, SourceKind.HIVE)


class RegistryEntryKind(StrEnum):
    """Kind of a registry entry, shown in the same column as an :class:`EntryKind`.

    Attributes:
        KEY: A registry key.
        VALUE: A value of a key.

    Example:
        >>> str(RegistryEntryKind.VALUE)
        'value'
    """

    KEY = "key"
    VALUE = "value"


class Capability(StrEnum):
    """A metadata field a snapshot root can provide.

    A field whose capability a root lacks is stored as NULL and compared as not comparable.

    Attributes:
        MODE: POSIX permission and type bits.
        OWNER: Owner and group (ids and names).
        CTIME: Inode change time.
        FILE_ID: Inode number or Windows file id.
        NLINK: Hard link count.
        WIN_ATTRIBUTES: Windows file attributes and reparse tag.
        BIRTH_TIME: Creation time.
        ACL: Access control list.
        SIGNATURE: Executable code signature.

    Example:
        >>> Capability.WIN_ATTRIBUTES.value
        'win_attributes'
    """

    MODE = "mode"
    OWNER = "owner"
    CTIME = "ctime"
    FILE_ID = "file_id"
    NLINK = "nlink"
    WIN_ATTRIBUTES = "win_attributes"
    BIRTH_TIME = "birth_time"
    ACL = "acl"
    SIGNATURE = "signature"


class ExeType(StrEnum):
    """Executable format detected from a file's first bytes.

    Attributes:
        PE: Windows Portable Executable.
        ELF: Executable and Linkable Format.
        MACHO: Mach-O, thin or fat.
        SCRIPT: A text file starting with a ``#!`` line.

    Example:
        >>> ExeType.MACHO.value
        'macho'
    """

    PE = "pe"
    ELF = "elf"
    MACHO = "macho"
    SCRIPT = "script"


class DiffCategory(StrEnum):
    """Category of one difference between two snapshots.

    Declaration order is the order in which reports list the categories.

    Attributes:
        ADDED: The entry exists only in the new snapshot.
        DELETED: The entry exists only in the old snapshot.
        MODIFIED: The content changed.
        SILENT: The content changed while the modification time stayed the same, in what can be the
            same file (see :func:`~sysdelta.domain.classify.classify_pair`).
        METADATA: Only metadata changed.
        TYPE_CHANGED: The entry kind changed (for example file to directory).
        SELF: The change is the tool's own footprint.

    Example:
        >>> [category.value for category in DiffCategory][:2]
        ['added', 'deleted']
    """

    ADDED = "added"
    DELETED = "deleted"
    MODIFIED = "modified"
    SILENT = "silent"
    METADATA = "metadata"
    TYPE_CHANGED = "type_changed"
    SELF = "self"


class IncludeGroup(StrEnum):
    """A group of differences hidden by default that a user can include.

    Attributes:
        NOISE: Changes that carry no information (for example access times).
        VOLATILE: Changes under paths that change constantly (caches, logs).
        SELF: Changes the tool itself caused.

    Example:
        >>> IncludeGroup("volatile") is IncludeGroup.VOLATILE
        True
    """

    NOISE = "noise"
    VOLATILE = "volatile"
    SELF = "self"


class EntrySetOption(StrEnum):
    """A snapshot option that decides which entries a walk records, in ``SnapshotOptions`` order.

    Each value is the name of its ``SnapshotOptions`` field. ``max_hash_size`` decides whether a
    file's content is compared (a :class:`HashOption`); ``keep_text_under``, ``signatures`` and
    ``system`` change only what is recorded about an entry, or which roots a run has, which the
    root labels already show.

    Attributes:
        ONE_FILE_SYSTEM: Directories on another filesystem than the root's are not descended into.
        EXCLUDES: The user's exclude rules.

    Example:
        >>> [option.value for option in EntrySetOption]
        ['one_file_system', 'excludes']
    """

    ONE_FILE_SYSTEM = "one_file_system"
    EXCLUDES = "excludes"


class HashOption(StrEnum):
    """A snapshot setting that decides whether a diff can compare a file's content by its hash.

    A file is compared by content only when both snapshots hashed it with the same algorithm, so a
    difference in one of these leaves files a diff cannot compare by content: a content change
    of such a file is missed, or shows only through its size or times. Each value is the name of
    its field: ``hash_algorithm`` of ``SnapshotMeta``, ``max_hash_size`` of ``SnapshotOptions``.

    Attributes:
        HASH_ALGORITHM: The content hash algorithm (``--hash``).
        MAX_HASH_SIZE: The size above which a file is not hashed (``--max-hash-size``).

    Example:
        >>> [option.value for option in HashOption]
        ['hash_algorithm', 'max_hash_size']
    """

    HASH_ALGORITHM = "hash_algorithm"
    MAX_HASH_SIZE = "max_hash_size"


class ExportFormat(StrEnum):
    """File format of an export.

    Attributes:
        CSV: Comma-separated values with a header row.
        JSONL: One JSON object per line.

    Example:
        >>> ExportFormat.JSONL.value
        'jsonl'
    """

    CSV = "csv"
    JSONL = "jsonl"


class StoreKind(StrEnum):
    """Kind of a sysdelta store file.

    Attributes:
        SNAPSHOT: A snapshot store (``.sdsnap``).
        DIFF: A diff store (``.sddiff``).
        PROCMON: A result of ``sysdelta procmon`` (``.sdproc``).

    Example:
        >>> StoreKind.DIFF.value
        'diff'
    """

    SNAPSHOT = "snapshot"
    DIFF = "diff"
    PROCMON = "procmon"


class NoticeCode(StrEnum):
    """Code of a warning a command reports beside its result.

    Attributes:
        OUTPUT_INSIDE_ROOT: The output file lies inside a snapshotted root.
        SIGNATURES_UNAVAILABLE: Signatures were requested but cannot be read here.
        UNPAIRED_ROOT: A root label exists in only one of the two snapshots.
        ENTRY_ERRORS: Some entries could not be read.
        MOUNTS_SKIPPED: Directories on another filesystem, or Windows reparse points, were recorded
            but not descended into.
        OPTIONS_DIFFER: The two snapshots of a diff differ in an option that changes which entries
            a walk records (an :class:`EntrySetOption`) or which files can be compared by content
            (a :class:`HashOption`).
        LEFTOVER_PARTIALS: Partial files of the output from other runs lie beside it (a run that
            stopped, or one still writing), or its directory could not be searched for them.
        REGISTRY_UNREAD: Some registry keys could not be read; what lies below them is not recorded.
        HIVE_NOT_RECOVERED: The last write to a hive file did not finish, so it can lack its newest changes.
        HIVE_DAMAGED: A hive file holds damaged records, which were left out.
        HIVE_MISSING: A hive a Windows folder should hold is missing or cannot be read.
        PROTECTED_HIVES: The snapshot holds the SAM and SECURITY hives, account password hashes included.
        LOG_NO_EVENTS: No event of the Process Monitor logs changes anything.
        LOG_OTHER_HOST: A log was recorded on another computer than the snapshots.
        LOG_NO_OVERLAP: No event of the logs lies between the two snapshots.
        LOG_WITHOUT_DATES: A log is a CSV, whose times have no date, so events outside the two snapshots count too.
        LOG_USER_UNKNOWN: The log's ``HKCU`` can be the hive of several users, or of none in the diff.
        LOG_DAMAGED_EVENTS: Events of the logs could not be read and were left out.
        LOG_UNKNOWN_OPERATIONS: The logs hold operations sysdelta does not know.
        LOG_NO_WINDOWS_ROOT: No folder of the diff has a Windows path, so no event of a log can be about its files.
        LOG_ROOT_UNSEEN: A root has changes and no event of the logs lies in it, so the logs may name it differently.

    Example:
        >>> NoticeCode.ENTRY_ERRORS.value
        'entry_errors'
    """

    OUTPUT_INSIDE_ROOT = "output_inside_root"
    SIGNATURES_UNAVAILABLE = "signatures_unavailable"
    UNPAIRED_ROOT = "unpaired_root"
    ENTRY_ERRORS = "entry_errors"
    MOUNTS_SKIPPED = "mounts_skipped"
    OPTIONS_DIFFER = "options_differ"
    LEFTOVER_PARTIALS = "leftover_partials"
    REGISTRY_UNREAD = "registry_unread"
    HIVE_NOT_RECOVERED = "hive_not_recovered"
    HIVE_DAMAGED = "hive_damaged"
    HIVE_MISSING = "hive_missing"
    PROTECTED_HIVES = "protected_hives"
    LOG_NO_EVENTS = "log_no_events"
    LOG_OTHER_HOST = "log_other_host"
    LOG_NO_OVERLAP = "log_no_overlap"
    LOG_WITHOUT_DATES = "log_without_dates"
    LOG_USER_UNKNOWN = "log_user_unknown"
    LOG_DAMAGED_EVENTS = "log_damaged_events"
    LOG_UNKNOWN_OPERATIONS = "log_unknown_operations"
    LOG_NO_WINDOWS_ROOT = "log_no_windows_root"
    LOG_ROOT_UNSEEN = "log_root_unseen"


class OwnRole(StrEnum):
    """What an entry of a root is to sysdelta itself (see :class:`~sysdelta.domain.records.OwnEntry`).

    Attributes:
        FILE: The snapshot's own output.
        FOLDER: The folder that holds the output; writing the output changes its times.

    Example:
        >>> OwnRole("folder") is OwnRole.FOLDER
        True
    """

    FILE = "file"
    FOLDER = "folder"


class SubjectKind(StrEnum):
    """What a Process Monitor event or a change is about.

    Attributes:
        FILE: A file or folder.
        KEY: A registry key.
        VALUE: A registry value; it can have the same path as a key.

    Example:
        >>> SubjectKind("key") is SubjectKind.KEY
        True
    """

    FILE = "file"
    KEY = "key"
    VALUE = "value"


class ChangeEffect(StrEnum):
    """What a Process Monitor event did to its file, key or value.

    Attributes:
        CREATE: It was created.
        WRITE: Its content was written.
        METADATA: Its times, attributes or other data beside the content were set.
        SECURITY: Its owner or access list was set.
        DELETE: It was deleted.
        RENAME: It got another name.
        LINK: The file got one more name.
        HIVE: A hive was loaded or unloaded at the key.
        CHILD: Something directly inside the folder or key was made, removed or set.
        WRITE_BACK: System wrote it later, for a program the event does not name.
        POSSIBLE: The file was mapped for writing, so the program could have written it.
        READ: It was opened, read or queried; nothing changed.
        FAILED: The attempt failed.

    Example:
        >>> ChangeEffect.WRITE_BACK.value
        'write_back'
    """

    CREATE = "create"
    WRITE = "write"
    METADATA = "metadata"
    SECURITY = "security"
    DELETE = "delete"
    RENAME = "rename"
    LINK = "link"
    HIVE = "hive"
    CHILD = "child"
    WRITE_BACK = "write_back"
    POSSIBLE = "possible"
    READ = "read"
    FAILED = "failed"


class Explained(StrEnum):
    """Whether a Process Monitor log explains a change.

    Attributes:
        YES: A program that made the change is known.
        POSSIBLE: A program that could have made it is known.
        NO: The log names no program for it.

    Example:
        >>> [member.value for member in Explained]
        ['yes', 'possible', 'no']
    """

    YES = "yes"
    POSSIBLE = "possible"
    NO = "no"


__all__ = [
    "Capability",
    "ChangeEffect",
    "DeployTarget",
    "DiffCategory",
    "EntryKind",
    "EntrySetOption",
    "ExeType",
    "Explained",
    "ExportFormat",
    "HashAlgorithm",
    "HashOption",
    "HashState",
    "IncludeGroup",
    "NoticeCode",
    "OutputFormat",
    "OwnRole",
    "RegistryEntryKind",
    "SourceKind",
    "StoreKind",
    "SubjectKind",
]
