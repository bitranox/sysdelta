# ADR 0002: One SQLite File per Snapshot and per Diff

**Status:** Accepted

## Context

`sysdelta snap` records every entry below one or more roots: up to millions of rows, each with
its metadata, a content hash and optionally short text. `sysdelta diff` pairs two such records
and writes every difference; `show` and `export` read either result back. The store has to:

- hold more rows than fit in memory, written and read as streams, so that peak memory does not
  grow with the size of the tree;
- never leave a half-written result under the output name when a run fails or is interrupted;
- be one file a user can copy, keep and compare later, on Linux, macOS and Windows;
- pair an entry of one snapshot with the same entry of another, also on case-insensitive
  filesystems;
- say what it could not compare instead of reporting a field one side never recorded as a
  change.

## Decision

- **One SQLite file per snapshot (`.sdsnap`) and one per diff (`.sddiff`).** Each carries its
  own `PRAGMA application_id` (`SDS1` for a snapshot, `SDD1` for a diff) and
  `PRAGMA user_version` (the schema version: 3 for a snapshot, 2 for a diff), and a `meta`
  table describing the run. A
  reader tells the kind of a file from the application id, never from its name. Every
  connection is opened through a `file:` URI and runs with a 256 KiB page cache; no connection
  attaches a second database.
- **Written under a partial file of its own, renamed when complete.** The writer runs with the rollback
  journal off and without syncs, which is safe only because nothing but the finished file ever
  carries the output name: the partial file is renamed onto the output after the last row and
  the metadata are written, and removed on any failure before it is complete; when only that
  final rename fails or is refused, the finished partial file is kept and named in the error.
  Each run creates its partial file
  exclusively (`O_CREAT | O_EXCL`) under a name of its own, `<output>.<random hex>.partial`, so
  two runs writing one output never touch each other's file. With `--force` the last rename
  wins; without it the rename refuses a file that appeared at the output during the run
  (`OutputExistsError`), by `link` on POSIX and a non-replacing move on Windows. A
  partial file left by a crashed run stays: no run removes one, because a partial file of a
  run still working looks the same. The written file is mode 0600 on POSIX, set when the
  partial file is created, because a snapshot can hold kept file contents and the names and ACLs of a
  whole system. An existing output that is a directory or not a regular file is refused even
  with `--force`, and so is an output that is one of the command's own input stores.
- **CSV and JSON Lines are export formats only.** `export` writes the rows of a store to either
  format; nothing reads them back. Kept text content is never exported.
- **An entry is stored under its own name, beside its folded path.** The key of an entry is its
  root, its `match_key` (its relative path with `/` as separator, case-folded when the root is
  case-insensitive, without Unicode normalisation), its exact path and, for a name that is not
  valid text, its raw name. Entries whose paths fold to one `match_key` are entries of their own, and
  the store decides nothing about them: a key that depended on the entries beside it would change
  when one of those came or went. A name that a changing directory lists twice is one entry.
- **A snapshot names the entries that are sysdelta's own.** The run that writes an output is the
  only one that knows its exact name, so it stores the name of its output and of the folder
  holding it, per root (`own_entries`). A comparison by folded name could not tell the output
  from a user's file whose name differs only in case. A diff calls a row `self` by these
  names and, for a folder the run did not record, by the full path of the output, which every
  snapshot stores. Both are compared exactly, and an own file is never paired with one of the user.
- **A diff pairs by name.** Two snapshots are paired root by root (by label) and entry by entry in
  one merge of two ordered streams. Among the entries that share a `match_key`, equal names are the
  same entry; if exactly one is then left on each side, it is one entry whose name changed only in
  case (its row says so and names the old path); every other one was added or deleted, because nothing says which belongs to which. Memory
  holds at most one unpaired entry a side, however many names share a `match_key`. A label held case-insensitive
  in one snapshot and case-sensitive in the other is refused.
- **Capabilities decide what a diff may compare.** Each root records the capabilities its
  source provides (`mode`, `owner`, `ctime`, `file_id`, `nlink`, `win_attributes`,
  `birth_time`, `acl`, `signature`). A diff compares the fields of a capability only when both
  roots have it; the others are listed per root as `not_comparable` and never reported as a
  change. Content hashes are compared only when both snapshots used the same algorithm and it
  is not `none`; otherwise `content_hash` is listed as not comparable.

## Consequences

- **Bounded memory.** Rows are written in batches and read from cursors; nothing collects a
  whole snapshot or diff in a list. The batch sizes are the `[snapshot] batch_rows` and
  `[diff] batch_rows` settings.
- **A crash costs the run, not the data.** A run that fails or is interrupted leaves no file
  under the output name and an earlier output untouched; it has to be repeated from the start.
  There is no resume.
- **Queryable results.** A store can be opened with any SQLite client. The schema is part of
  the file format: a change to it raises `user_version`, and a reader refuses a version it does
  not know.
- **Exports are one-way.** A CSV or JSON Lines file cannot be compared or shown by sysdelta; to
  compare, keep the `.sdsnap` files.
- **Cross-platform comparisons stay honest.** A Windows snapshot and a Linux snapshot of the
  same data can be compared: fields only one side can provide are reported as not comparable,
  not as differences.
