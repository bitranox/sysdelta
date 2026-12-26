# ADR 0003: An Own Reader for Process Monitor's PML Logs

**Status:** Accepted

## Context

`sysdelta procmon` reads logs that Process Monitor saved. Its own format, PML, holds what a CSV with
the default columns leaves out: the computer's name, the date of an event, and the command line, user
and program path of each process. No description of the format by Microsoft is known. The Python library
[procmon-parser](https://github.com/eronnen/procmon-parser) (MIT license) reads it, but for this use:

- a log comes from anywhere, so every size and offset in it has to be checked before memory is
  taken or a place in the file is read; the library allocates by these numbers;
- a log holds millions of events, and memory must not grow with them; the library's reader class
  loads the table of all event offsets;
- a rename and a hard link name the new path only in the event's details, and a deletion holds its
  flag there; the library returns no details for these events.

Its parts could be put together without its reader class, but they are not part of its documented
interface.

## Decision

- **sysdelta decodes PML itself** (`adapters/procmon/pml.py` and `pml_layout.py`), with `struct` from
  the standard library. The layout follows procmon-parser 0.4.0, whose copyright line stands in the
  docstring of `pml_layout.py`.
- **Each offset, size and count is checked** against the size of the file and a fixed limit before
  it is used. An event that cannot be read is left out and counted; damage in the header or in the
  tables ends the run.
- **The offsets are read in pieces**, and one event is held at a time.
- **procmon-parser stays a development dependency.** `tests/test_procmon_pml.py` reads the same logs
  with both readers and compares them.
- **Only what is known is read:** version 9 of the format, from a 64-bit Windows, up to 4 GiB, because
  an event names its place with 32 bits. Another log is refused with the advice to save it again, to
  split the recording, or to save it as CSV.

## Consequences

- **No dependency at run time** for a format that few programs read, and no use of a library's
  internals that a new release may change.
- **A new version of the format is sysdelta's work.** Until it is done such a log is refused, not
  guessed at, and the CSV export remains as the way around.
- **The tests use generated logs only.** A real log lists every process of a computer with its
  command line, so none is in the repository. The writer of the test logs and the reader could share
  a mistake; the comparison with procmon-parser is there to find it.
