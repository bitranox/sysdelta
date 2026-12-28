r"""String-only path rules: match keys, root labels, display paths, sizes and root arguments.

Everything here works on ``str`` values and never touches the filesystem, so the same rule
gives the same answer on every operating system. Stored relative paths always use ``/``.

Example:
    >>> absolute_key("C:\\", case_insensitive=True)
    'c:'
    >>> parse_root_argument("win=/opt/img")
    ('win', '/opt/img')
"""

from __future__ import annotations

import re
import unicodedata
from typing import Final

LABEL_PATTERN: Final = r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$"

_LABEL_RE: Final = re.compile(LABEL_PATTERN)
# fullmatch, not match with "$": "$" also matches before a trailing newline. re.ASCII keeps
# IGNORECASE to ASCII case pairs: without it U+212A KELVIN SIGN matches "k", and the suffix
# lookup below has no entry for it.
_SIZE_RE: Final = re.compile(r"([0-9]+)([KMG]?)", re.IGNORECASE | re.ASCII)
_DRIVE_ROOT_RE: Final = re.compile(r"^[A-Za-z]:[\\/]?$")
_SIZE_FACTORS: Final = {"": 1, "K": 1024, "M": 1024**2, "G": 1024**3}
# What safe_text writes for a lone surrogate, which a name can also hold as ordinary characters.
_ESCAPE_RE: Final = re.compile(r"\\ud[89a-f][0-9a-f]{2}")
_LAST_C1: Final = 0x9F
# C0 controls, DEL and C1 controls, which can drive a terminal, and the Unicode characters that turn the
# writing direction, which can show the letters of a name in another order.
_CONTROL_RE: Final = re.compile(r"[\x00-\x1f\x7f-\x9f\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069]")

#: Suffix of the file an output is written to before it is renamed into place.
PARTIAL_SUFFIX: Final = ".partial"
#: Hex digits of the per-run token in a partial file's name, ``<output>.<token>.partial``.
PARTIAL_TOKEN_HEX_DIGITS: Final = 16
# The explicit class keeps the token to lowercase ASCII hex: \d and [[:xdigit:]] would let other
# digits and upper case through.
_PARTIAL_TAIL_RE: Final = re.compile(rf"\.[0-9a-f]{{{PARTIAL_TOKEN_HEX_DIGITS}}}{re.escape(PARTIAL_SUFFIX)}")
_PARTIAL_TAIL_LENGTH: Final = 1 + PARTIAL_TOKEN_HEX_DIGITS + len(PARTIAL_SUFFIX)


def safe_text(text: str) -> str:
    r"""Return *text* with every lone surrogate replaced by its literal escape.

    A lone surrogate stands for an undecodable byte of a POSIX file name. SQLite and UTF-8
    output refuse it, so it is written as the six characters of its escape instead.

    Args:
        text: Any string, possibly holding lone surrogates.

    Returns:
        The same text when it is valid UTF-8, else the text with each lone surrogate escaped.

    Example:
        >>> safe_text(chr(0xDCFF) + "a")
        '\\udcffa'
        >>> safe_text("plain")
        'plain'
    """
    return text.encode("utf-8", "backslashreplace").decode("utf-8")


def match_key(rel_path: str, *, case_insensitive: bool) -> str:
    """Return the key two relative paths are paired on.

    Args:
        rel_path: A relative path with ``/`` separators.
        case_insensitive: Whether the root's filesystem ignores case.

    Returns:
        ``rel_path.casefold()`` on a case-insensitive root, else *rel_path* unchanged. No
        Unicode normalisation is applied.

    Example:
        >>> match_key("Dir/File.TXT", case_insensitive=True)
        'dir/file.txt'
        >>> match_key("Dir/File.TXT", case_insensitive=False)
        'Dir/File.TXT'
    """
    return rel_path.casefold() if case_insensitive else rel_path


def absolute_key(path: str, *, case_insensitive: bool) -> str:
    r"""Return the comparison key of an absolute path.

    Every ``\`` becomes ``/``, trailing ``/`` characters are removed (``"/"`` stays), and the
    result is case-folded on a case-insensitive root.

    Args:
        path: An absolute path in the operating system's own spelling.
        case_insensitive: Whether the path's filesystem ignores case.

    Returns:
        The normalised key.

    Example:
        >>> absolute_key("C:\\", case_insensitive=True)
        'c:'
        >>> absolute_key("/tmp/Tree/", case_insensitive=False)
        '/tmp/Tree'
        >>> absolute_key("/", case_insensitive=False)
        '/'
    """
    key = path.replace("\\", "/").rstrip("/") or "/"
    return key.casefold() if case_insensitive else key


def default_label(os_path: str, *, case_insensitive: bool) -> str:
    r"""Return the label of a root given without one.

    It is the root's :func:`absolute_key`, so two spellings of one root get one label.

    Args:
        os_path: The root's absolute path.
        case_insensitive: Whether the root's filesystem ignores case.

    Returns:
        The label.

    Example:
        >>> default_label("C:\\", case_insensitive=True) == default_label("c:/", case_insensitive=True)
        True
    """
    return absolute_key(os_path, case_insensitive=case_insensitive)


def is_filesystem_root(os_path: str) -> bool:
    r"""Tell whether *os_path* names the root of a whole filesystem.

    Args:
        os_path: An absolute path.

    Returns:
        True for ``"/"`` and for a drive root such as ``C:``, ``C:\`` or ``c:/``.

    Example:
        >>> is_filesystem_root("/")
        True
        >>> is_filesystem_root("C:\\")
        True
        >>> is_filesystem_root("/tmp")
        False
    """
    return os_path == "/" or _DRIVE_ROOT_RE.fullmatch(os_path) is not None


def display_path(os_path: str, rel_path: str) -> str:
    r"""Join a root path and a stored relative path for display.

    The separator is ``\`` when *os_path* holds ``\`` and no ``/``, else ``/``.

    Args:
        os_path: The root's absolute path in the operating system's own spelling.
        rel_path: The entry's relative path with ``/`` separators, ``"."`` for the root itself.

    Returns:
        The full path in the root's spelling.

    Example:
        >>> display_path("C:\\data", "a/b")
        'C:\\data\\a\\b'
        >>> display_path("/", "tmp/x")
        '/tmp/x'
        >>> display_path("/opt/t", ".")
        '/opt/t'
    """
    if rel_path == ".":
        return os_path
    sep = _separator(os_path)
    return os_path.rstrip(sep) + sep + rel_path.replace("/", sep)


def _separator(os_path: str) -> str:
    """The separator of the operating system *os_path* was written on."""
    return "\\" if "\\" in os_path and "/" not in os_path else "/"


def path_below_root(os_path: str, path: str) -> str | None:
    r"""Return the relative path under which a root holds *path*; the reverse of :func:`display_path`.

    Both paths are compared as text, exactly: another case, another Unicode form or a way through a
    link is another path. Both are stored paths (:func:`safe_text`), in which an undecodable byte and
    a name that spells out its escape look alike. Such a *path* could mean two different files, so it
    has no answer. On Windows that also covers a name like ``udc80`` right after a separator.

    Args:
        os_path: The root's absolute path as stored.
        path: The absolute path of a file as stored.

    Returns:
        The relative path with ``/`` separators, or None when *path* is not below the root or can
        mean more than one file.

    Example:
        >>> path_below_root("C:\\data", "C:\\data\\a\\out.sdsnap")
        'a/out.sdsnap'
        >>> path_below_root("/", "/tmp/out.sdsnap")
        'tmp/out.sdsnap'
        >>> path_below_root("/opt/t", "/opt/tree/out.sdsnap") is None
        True
        >>> path_below_root("/opt/t", safe_text("/opt/t/d" + chr(0xDCFF) + "/out.sdsnap")) is None
        True
    """
    sep = _separator(os_path)
    root = os_path.rstrip(sep) + sep
    if not path.startswith(root) or path == root or _ESCAPE_RE.search(path) is not None:
        return None
    return path[len(root) :].replace(sep, "/")


def parse_size(text: str) -> int:
    """Parse a byte size such as ``"10k"`` or ``"1M"``.

    Accepts ASCII digits with an optional ASCII ``K``, ``M`` or ``G`` suffix (either case), which
    multiply by 1024, 1024**2 and 1024**3. Nothing else, not even surrounding whitespace or a
    character that only Unicode case folding turns into one of the suffixes (U+212A KELVIN SIGN).

    Args:
        text: The size as written in configuration or on the command line.

    Returns:
        The size in bytes.

    Raises:
        ValueError: *text* is not of that form; the message quotes it.

    Example:
        >>> parse_size("10k")
        10240
        >>> parse_size("1.5M")
        Traceback (most recent call last):
        ...
        ValueError: invalid size '1.5M': expected digits with an optional K, M or G suffix
    """
    match = _SIZE_RE.fullmatch(text)
    if match is None:
        msg = f"invalid size {text!r}: expected digits with an optional K, M or G suffix"
        raise ValueError(msg)
    digits, suffix = match.groups()
    return int(digits) * _SIZE_FACTORS[suffix.upper()]


def parse_root_argument(value: str) -> tuple[str | None, str]:
    r"""Split a root argument of the form ``LABEL=PATH``.

    The text before the first ``=`` is a label only when it matches :data:`LABEL_PATTERN`
    and a path follows; otherwise the whole value is the path (``C:\x=y``, ``./a=b``).

    Args:
        value: The argument as given.

    Returns:
        ``(label, path)``, with ``label`` None when the value carries no label.

    Example:
        >>> parse_root_argument("win=/opt/img")
        ('win', '/opt/img')
        >>> parse_root_argument("/tmp/a=b")
        (None, '/tmp/a=b')
    """
    label, sep, rest = value.partition("=")
    if sep and rest and _LABEL_RE.fullmatch(label) is not None:
        return label, rest
    return None, value


def printable(text: str) -> str:
    r"""Escape control characters so a file name cannot send terminal escapes or show its letters in another order.

    Each C0 control (U+0000 to U+001F), DEL (U+007F) and C1 control (U+0080 to U+009F)
    becomes ``\xNN`` with two lower-case hex digits, each character that turns the writing direction
    (U+061C, U+200E, U+200F, U+202A to U+202E, U+2066 to U+2069) ``\uNNNN``; everything else is kept.

    Args:
        text: Text to show on a terminal.

    Returns:
        The escaped text.

    Example:
        >>> printable("a\x1b[31mb")
        'a\\x1b[31mb'
        >>> printable("a b")
        'a b'
        >>> printable("a" + chr(0x202E) + "b")
        'a\\u202eb'
    """
    return _CONTROL_RE.sub(lambda found: _escape(ord(found.group())), text)


def _escape(code: int) -> str:
    return f"\\x{code:02x}" if code <= _LAST_C1 else f"\\u{code:04x}"


def _is_partial_name(name: str) -> bool:
    """Whether *name* ends in ``.<16 hex>.partial`` after at least one other character."""
    start = len(name) - _PARTIAL_TAIL_LENGTH
    return start > 0 and _PARTIAL_TAIL_RE.fullmatch(name, start) is not None


def partial_owner(name: str) -> str | None:
    """Return the output that *name* is a partial file of, or None.

    sysdelta writes an output through a partial file named ``<output>.<16 hex>.partial`` in the
    output's directory, one name per run. A run that is killed leaves that file behind, and a
    run still in progress is writing one; either way it is sysdelta's own file, never a file of
    the user's. The test is exact: 16 lowercase hex digits, ``.partial`` in lower case, nothing
    after it. A partial of a name that is itself a partial name has no owner, because a partial
    file is never an output. The same rule serves a file name and a whole path or key: the
    owner is everything before the token.

    Args:
        name: A file name, a path or an :func:`absolute_key`.

    Returns:
        *name* without its ``.<16 hex>.partial`` tail, or None when *name* has no such tail
        or what is left is itself a partial name.

    Example:
        >>> partial_owner("out.sdsnap.0123456789abcdef.partial")
        'out.sdsnap'
        >>> partial_owner("out.sdsnap.0123456789ABCDEF.partial") is None
        True
    """
    if not name.endswith(PARTIAL_SUFFIX) or not _is_partial_name(name):
        return None
    owner = name[:-_PARTIAL_TAIL_LENGTH]
    return None if _is_partial_name(owner) else owner


def own_name_key(name: str, *, case_insensitive: bool) -> str:
    """Return the form in which *name* is compared with the tool's own file names.

    Only sysdelta's own output and its partial files are compared this way; every other name is
    compared as the operating system returns it. A filesystem may list a name in another Unicode
    form than the one it was created with (HFS+ lists the decomposed form), so a name the user
    typed composed would otherwise miss the file the tool itself wrote. The key is the composed
    form (NFC); on a case-insensitive root it is the canonical caseless form, case-folded between
    two decompositions so that a precomposed letter and its decomposed spelling fold alike.

    Args:
        name: A file name, a path or an :func:`absolute_key`.
        case_insensitive: Whether the root compares names without regard to case.

    Returns:
        The NFC form of *name*, case-folded on a case-insensitive root; ASCII text is only
        case-folded, since no normalisation changes it.

    Example:
        >>> own_name_key("cafe" + chr(0x301), case_insensitive=False) == "caf" + chr(0xE9)
        True
        >>> own_name_key("OUT.sdsnap", case_insensitive=True)
        'out.sdsnap'
    """
    if name.isascii():
        return name.casefold() if case_insensitive else name
    decomposed = unicodedata.normalize("NFD", name)
    if case_insensitive:
        decomposed = unicodedata.normalize("NFD", decomposed.casefold())
    return unicodedata.normalize("NFC", decomposed)


__all__ = [
    "LABEL_PATTERN",
    "PARTIAL_SUFFIX",
    "PARTIAL_TOKEN_HEX_DIGITS",
    "absolute_key",
    "default_label",
    "display_path",
    "is_filesystem_root",
    "match_key",
    "own_name_key",
    "parse_root_argument",
    "parse_size",
    "partial_owner",
    "path_below_root",
    "printable",
    "safe_text",
]
