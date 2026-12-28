# Changelog

All notable changes to this project will be documented in this file following
the [Keep a Changelog](https://keepachangelog.com/) format.

## [Unreleased]

## [3.0.0] - 2026-12-28

### Added

- A Windows program that needs no Python: `sysdelta.exe` and its libraries in one folder, packed as
  `sysdelta-<version>-windows-x86_64.zip`, with an icon and with its name and version in the file
  details. INSTALL.md says how to check the download and start it. The zip carries the licence texts of
  Python and of the packages it contains in `THIRD-PARTY-LICENSES.txt`.
- `sysdelta snap` records the entries of one or more directory trees (`--path DIR` or
  `--path LABEL=DIR`, repeatable) or of the whole system (`--system`) into one `.sdsnap` SQLite
  file (`-o`): metadata of every entry and, for regular files, a content hash
  (`--hash sha256|xxh3|blake3|none`, `--max-hash-size`), the executable type and optionally the
  text of small UTF-8 files (`--keep-text-under`, at most 16M; stored in the snapshot, not read
  back by `diff`, `show` or `export`). Further options: `--exclude`
  (`.gitignore` syntax), `--one-file-system`, `--ignore-case/--no-ignore-case`, `--force`,
  `--json`. Entries that cannot be read are recorded with their error and counted, and do not
  fail the run.
- `sysdelta diff OLD NEW -o FILE` compares two snapshots and writes every difference to one
  `.sddiff` SQLite file, each classified as added, deleted, modified, silent (content changed,
  mtime known and unchanged), metadata, type_changed or self (what sysdelta itself caused). The summary
  hides noise (a changed access time or registry key time alone), volatile cache and temp areas and what
  sysdelta caused unless `--include noise|volatile|self|all` names them. Fields only one snapshot can provide are
  reported as not comparable, never as a change. Options: `--force`, `--json`.
- The registry in snapshots: `sysdelta snap --registry` (the running Windows), `--hive NAME=FILE`
  (single hive files, repeatable) or `--windows-root DIRECTORY` (a Windows that is not running, for
  example a mounted disk; on Linux and macOS too), alone or together with files. `diff`, `show` and
  `export` treat keys and values like files, with the columns `value_name`, `value_type` and `data`
  (`old_type`, `new_type`, `old_data`, `new_data` in a diff, and `old_value_name` for a value whose name
  changed only in case; `show` prints the earlier name as `(was ...)`). `--protected-hives` includes all of
  SAM and SECURITY, account password hashes among them. A hive whose last write did not finish
  gives a warning, because its newest changes may be missing. Windows notes when a program last ran,
  and which programs a user started from the desktop; such a note about the program running sysdelta is
  in the category `self` when both snapshots read the running registry of one computer. What a snapshot could have lost with a key it could not
  read whole is not reported as added or deleted; a warning counts such keys.
- `sysdelta procmon DIFF LOG...` names the program behind each change of a diff, from logs that
  Process Monitor saved as PML or CSV. The report lists each change with its programs, the changes no
  event explains, the totals per program and the counts; a program that could have written through a
  memory map is marked `possible`. A hard link explains the new name and the changed number of names
  of the linked file, not its content. `-o FILE` keeps the result in one `.sdproc` SQLite file; without it
  the result lies in a private file of the user's cache folder and is deleted at the end, also when
  the run is stopped by a signal. Report and result hold the
  command lines of the programs, which can hold passwords. Options: `--all-events` (reads and
  failed attempts too, marked `[read]` and `[failed]` and left out of the totals), `--user SID`
  (whose registry the log calls `HKCU`), `--include`, `--force`, `--json`. On a terminal a line
  every five seconds says how many events were read. A log can be read on Linux, macOS and Windows.
  A file renamed or linked on a network share is found under its new name too, which Windows words
  `\??\UNC\server\share\...`, and a snapshot of `\\?\UNC\server\share` meets the log's `\\server\share`.
  A file that was marked for deletion and then kept counts as never deleted, so the program that wrote
  it is still named after another one renamed it. A file opened with Delete On Close counts as deleted
  even if a later event takes a mark back, because Windows deletes it all the same. A program that
  several files of one recording name is listed once, with its events added up. When no event of the
  logs lies in a root that changed, a warning names the root: the log may name the place differently,
  or was filtered.
- `sysdelta show` lists a result of `procmon` too, filtered also by `--process NAME` and
  `--unexplained`, repeats the warnings of the run that wrote it and says which user the log's `HKCU` was
  taken for (`user_sid` with `--json`), and `sysdelta export` writes one, with a row for each change and each thing a
  program did to it.
- On Windows a snapshot, diff, result of `procmon` or export can be read only by the user who
  made it, administrators and the system, whatever the folder it is written to allows. On Linux and macOS its mode is 0600.
- Configuration section `[registry]`: `keep_data_max_bytes` (default 65536), the largest registry
  value whose data a snapshot keeps.
- `sysdelta show FILE` lists the rows of a snapshot or a diff, filtered by `--category`,
  `--include` (diff only), `--path GLOB` and `--limit N`, with `--json` for one JSON document.
- `sysdelta export FILE --format csv|jsonl -o OUT` writes every row of a snapshot or a diff to
  CSV (UTF-8 with a byte order mark, formula-like text prefixed with `'`) or JSON Lines; kept
  text content is never exported. Options: `--force`, `--json`.
- The text `snap` keeps in memory does not grow with `hash_workers`: no more files are read
  ahead than may keep 64 MiB of text together, beside a batch, which is written once its kept
  text reaches 64 MiB (so it holds less than 64 MiB plus the one text that closed it). Only a
  regular file walked without an error counts toward that bound: a directory, a symbolic link,
  another entry or an error row is never read and takes no share of it, so a tree of many
  directories still reads its files in parallel under `--keep-text-under 16M`.
- `show` and `export` check every column of a diff row as they do for a snapshot row: a damaged
  `.sddiff` (an unknown kind, a non-integer size) stops them with exit 1 and an error naming the
  column.
- A snapshot whose stored `options` cannot be read is refused (exit 1) with an error naming the
  option, `invalid snapshot metadata: options.one_file_system: expected true or false`, or
  `options:` before the JSON error when the entry is no JSON; it named no field before.
- Configuration sections `[snapshot]` (`hash_workers`, `batch_rows`, `read_chunk_bytes`) and
  `[diff]` (`batch_rows`), deployed as `config.d/50-snapshot.toml`; an invalid value stops `snap`
  or `diff` with exit 78.
- `snap`, `diff` and `export` write to a partial file of their own (`<output>.<random hex>.partial`,
  created exclusively in the output's directory), rename it into place when complete and delete
  it on any failure before it is complete, a stop by a signal included (a failing delete never hides the
  original error), so two
  runs on one output never share a file; the file is created with mode 0600 on POSIX, and refuse an output that is a directory or not a
  regular file (even with `--force`); `diff` and `export` also refuse an output that is one of
  their input files.
- `snap` with `--one-file-system` (implied by `--system` on POSIX) reports the directories it did
  not descend into because they lie on another filesystem (a separate `/home` partition, a
  btrfs subvolume, the macOS Data volume) in one `mounts_skipped` warning naming their count and
  the first three, instead of leaving them out silently.
- `snap` recognises its own output and partial file by identity (same name in the same
  directory, compared by device and inode) instead of by spelling, and judges
  `output_inside_root` on the real locations of output and root: an output spelled through a
  symlink into a scanned root is no longer walked and hashed while it is written, and it is
  warned about.
- A partial file of an output (`<output>.<16 lowercase hex>.partial` in the output's directory),
  left by a run that was killed or written by a run still in progress, is sysdelta's own file:
  `diff` reports one as `self`, not `added`. `snap` leaves out only its own output and its own
  current partial file (by identity) and records every other such file inside a scanned root as
  a normal row, so a file someone names like a partial file cannot hide from the snapshot. Only
  a regular file (or the error row of one that vanished while it was walked) can be a partial
  file: a directory, a symbolic link, a FIFO, a socket or a device with such a name, and a row
  whose kind changed between the two snapshots (a directory replaced by a file of that name), is
  recorded, descended and diffed like any other entry and shown by `show`. `snap` and `procmon -o`
  name the partial files beside their output in a
  `leftover_partials` warning (the count of all of them and the first three paths) and never
  deletes them, because a partial file another run is still writing looks exactly like a
  leftover. A directory that cannot be searched for them is named in the same warning. The
  warning counts only regular files, and a partial file whose name differs from the output's
  only in case (`OUT.sdsnap.<16 hex>.partial` beside `-o out.sdsnap`) when it is the same file
  as the output's spelling of that name, as in a directory that ignores case (Windows, macOS by
  default).
- `diff` groups a row as `self` only when it is sysdelta's own output by its exact name, a leftover
  partial file of it, or the folder holding it with nothing but its times changed. A snapshot
  records these names per root when it is taken (`own_entries`), so the output is `self` in every
  root that holds it, also when it was given through a symbolic link, when the second snapshot
  spells the root another way, and when it lies on a mount the first snapshot did not enter. A
  user's file whose name differs from the output's only in case or Unicode form is `added`,
  `deleted` or `modified` like any other. A file at exactly the full path a snapshot stores for its
  output is `self` too, which covers an output in a folder the first snapshot did not record: outside
  its roots, under another label, left out by `--exclude`, below a mount or not listable. The output
  still shows as `added` when it, or its folder, was renamed (also only in case) or moved between the
  two snapshots. It also does when the
  first snapshot did not record the folder and the stored path cannot be matched: the second one
  reaches it by another spelling (a link, another spelling of the root), the disk lists the output in
  another case or Unicode form than the one given, or the path is not valid text.
- `snap` recognises its own output and its partial file when a filesystem lists the name in
  another Unicode form than the one given (HFS+ lists `cafe` with a combining accent for a composed
  `-o` name), or in another case on a case-insensitive root, and only when it is the same file: on a
  filesystem that keeps the spellings apart (a root snapped with `--ignore-case` on Linux, a
  decomposed name beside a composed one on ext4) it is a user's file or directory and `snap` records
  it with everything below it. The spelling the disk lists is recorded as sysdelta's own as well.
- `snap` lists a directory only if its path still names the directory it recorded (same device
  and inode). A directory replaced while the walk runs, by a symlink or junction to somewhere
  else or by another directory moved into its place, keeps its recorded row with the error
  `DirectoryChangedError`, and the replacement's entries are not listed under it. On POSIX the
  check and the listing go through one open directory handle.
- `snap` stores a file's hash and kept text only when the file it read is the entry the walk
  recorded. A file written after the walk described it, or while it was read (another size or
  modification time), gets the error `FileChangedError`; a path that names another file by then
  (another device or inode, as when a parent directory was swapped for a symlink to somewhere
  else or another filesystem was mounted over it) gets `FileReplacedError`. Such a row holds no hash and no text, so a file written during the
  snapshot is no longer reported `silent` by the next diff, and a file outside the root is no
  longer hashed under an inside row.
- Without `--force`, `snap`, `diff` and `export` no longer replace an output file that appeared
  while they ran (another run's or another program's): the final rename refuses it with
  `OutputExistsError`, the file stays as it was and the run's finished partial file is kept and
  named in the error (next item). Of two
  runs on one output without `--force`, the first to finish keeps the output and the second is
  refused. On a file system without hard links (FAT, exFAT, many SMB shares) the output name is
  checked right before the rename, so only a file created between that check and the rename is
  still replaced. With `--force` the output is replaced as before. A symbolic link at the output
  whose target is missing now counts as an existing output and is refused before the work
  without `--force` (it was replaced before).
- When only the final rename of `snap`, `diff` or `export` fails or is refused (on Windows an old
  output open in another program, `--force` or not; an output that appeared during the run,
  without `--force`), the finished partial file is kept and the error ends with
  `; the finished <snapshot|diff|export> is kept as <path> (rename it yourself, or delete it)`,
  so a long run's work is no longer deleted at its last step. The exception type and the exit
  code (1) are unchanged. The kept file is not removed by any later run; the next `snap` of the
  same output names it in its `leftover_partials` warning, records it as a row when a scanned
  root holds it, and a later `diff` shows that row as `self`. A failure before the content is
  complete, or a signal during the rename, still removes the partial file.
- A store on a UNC path (`\\server\share\x.sdsnap`, `\\localhost\C$\...`) can be written and
  read: `snap`, `diff`, `show` and `export` failed on it with `StoreAccessError` ("invalid uri
  authority", or "unable to open database file" for `localhost`), because the `file:` URI
  `Path.as_uri()` builds puts the server in the authority, which SQLite refuses. The URI now has
  an empty authority with the server first in its path (`file:////server/share/x.sdsnap`).
- `snap --keep-text-under` keeps the text of a file under that size also when the file is not
  hashed because it is larger than `--max-hash-size`: such a file was stored with
  `hash_state` `skipped_size` and no text, against the option's help and the documentation.
  Its content is now read to the end (at most `--keep-text-under` bytes) to keep the text; the
  hash is still not computed.
- A stop of `snap` no longer waits for every file a worker is reading to be read to its end
  (minutes on a large file): the reader checks the run's stop after every chunk
  (`read_chunk_bytes`) and gives the file up, so the run stops and removes its partial file
  after at most one more chunk per worker (the exit code of an interrupted command is under
  Changed).
- `snap` stops reading a file once neither the hash nor the kept text needs more of it: a file
  not hashed (`--hash none`, or over `--max-hash-size`) that grew while it was read is no longer
  read to its end before its row gets `FileChangedError`.
- The text `snap` keeps for a file is at most the file's walked size, the room the in-flight text
  bound reserved for it. A read that returns more bytes than that keeps no text (it is not cut):
  a file that grew while it was read, or a file the filesystem reports smaller than it serves,
  such as a `/proc` file with size 0, which kept up to `--keep-text-under` bytes of text before.
- `snap --path ""` (an empty value, as from an unset shell variable) is a usage error (exit 2,
  "the path is empty") and writes no output; it snapshotted the current directory before.
- An empty `-o` of `snap`, `diff` or `export` is a usage error (exit 2,
  `-o/--output "": the path is empty`) and writes no file. It was refused with exit 1 as
  "the output path is a directory", naming the current directory.
- `snap --json` reports each root's `label` and `os_path` in the form the snapshot stores them,
  the form `show --json` reports them in: an undecodable byte of a POSIX name is written as its
  escape (`u\\udcffd`). It was a JSON lone-surrogate escape (`u\udcffd`) that reads back as a
  different string than the stored one.
- On Linux a root's `fs_type` is the filesystem mounted last when several are stacked on the
  same mount point (the one a path there reaches); it was the first, hidden one.
- `diff` warns with `options_differ` when the two snapshots were taken with a different
  `--one-file-system` or different `--exclude` rules, the only options that change which entries
  a walk records: one warning per such option, in that order, before any `unpaired_root`
  warning, each saying what the difference does (the entries below a directory on another
  filesystem are reported as added, or as deleted, naming the side that did not descend; an
  entry one rule set leaves out and the other records is reported as added or deleted). After
  them, a different `--hash` (naming both algorithms) or `--max-hash-size` (naming both limits)
  gives one `options_differ` warning each, saying that content changes may be missed or show only
  as metadata: a file one snapshot did not hash under the same algorithm is not compared by
  content. The `--max-hash-size` warning is given only when both snapshots hash with the same
  algorithm. `--keep-text-under`, `--signatures` and `--system` give no warning.
- `diff` repeats the `entry_errors` warning, after any `unpaired_root` warning, once for each
  input snapshot that recorded entries it could not read (old before new), naming the side and
  the count: a directory one snapshot could not list has no children there, so files that still
  exist are reported as `deleted` (new side) or `added` (old side). `diff` warned nothing before.
- A file time outside the signed 64-bit nanosecond range (before 1678 or after 2262) is kept
  exactly: the snapshot stores the nearest bound in the time column and the exact value in the
  new `files.exact_times` column, so `diff` reports a change between two such times. It was
  stored as NULL, and two such times were never compared. The
  `.sddiff` mtime columns stay 64-bit integers and are NULL for such a time.
- `diff` reports an entry that one snapshot could not stat (stored as kind `other` with its
  error, for example a file in a directory without search permission, or one deleted between
  its directory's listing and its stat) as `metadata` with `changed` `["error"]`. It was
  `type_changed` (`["kind"]`), since the stored kind `other` was compared as a real kind;
  two such rows with the same error are unchanged.
- `show` and `export` refuse a `.sddiff` whose change rows name a root that has no row in its
  `roots` table (`StoreFormatError`, "invalid change row: root ... has no roots row", exit 1):
  such rows were left out of the listing, its total and the export without a word.
- `show`, `export` and `diff` refuse a `.sdsnap` whose entry rows name a `root_id` that has no
  row in its `roots` table (`StoreFormatError`, "invalid entry row: root_id N has no roots row",
  exit 1): such entries were left out of the listing, the export and the diff without a word.
- A `.sdsnap` entry row holding a value it cannot hold is reported as the one `Error:` line. After
  `show` and `export` the interpreter also printed "Exception ignored while closing generator"
  and a traceback ("Cannot operate on a closed database").
- `snap`, `diff` and `export` show a path holding an undecodable byte in the form the stores hold
  it, the six characters of its escape (`\udcff`), in every place they print one: the `output`
  field of `--json`, the `Snapshot written:`, `Diff written:` and `Exported ... to` lines, the
  root labels `snap` prints, and every warning and error message, in the envelope and on stderr.
  In `--json` text such a path held the escape of the lone surrogate itself (`\udcff` rather than
  `\\udcff`), which a JSON reader decodes into a different string than the stored one, and the
  human lines on stdout printed the byte as `?`.
- `snap --max-hash-size` and `--keep-text-under` refuse a size whose suffix is U+212A KELVIN
  SIGN (`1` followed by it) as a usage error (exit 2) naming the option. It matched `k` under
  Unicode case folding and then failed with an uncaught `KeyError` (exit 1 and a traceback).
- `ContentPlan` refuses a `chunk_bytes` below 1 with `ValueError`; a read of 0 bytes returns
  nothing, so every file would have been hashed as if it were empty. The `[snapshot]`
  `read_chunk_bytes` setting already refused such values, so only library use could reach it.
- `snap --no-ignore-case` keeps exclude rules case-sensitive on macOS and Windows too:
  `--exclude "*.TMP"` no longer removes `a.tmp` there. igittigitt (2.8.0 on macOS, 2.8.1 on
  Windows) ignores case by default on those systems, and before that wcmatch did on Windows, so
  a root taken as case-sensitive matched its excludes without regard to case while the snapshot
  recorded it as case-sensitive. The root's case rule now decides on every OS.
- A walker written to the pinned `WalkFiles(root, *, plan)` signature works with `snap` again:
  the report keywords (`on_boundary`, `on_self_path`, `on_own_entry`) are optional, and `snap`
  passes each only to a walker that declares it. The built-in walker declares all of them, with a
  no-op default, so its `mounts_skipped` warning and its extra `self_paths` spellings are
  unchanged.
- On Linux `snap` records a pseudo filesystem mounted below any root (proc, sysfs, cgroup2,
  devpts and the other kernel types listed in the module reference) as one directory row and
  does not walk into it; a snapshot of a container's root folder walked its `proc` and `sys`
  mounts. Such a mount is not named in `mounts_skipped`. Under `/` the `/proc`, `/sys`, `/dev`
  and `/run` paths are still left out entirely.
- On Linux the `fs_type` of a root given through a symbolic link is the type of the filesystem
  of its target, which is the one walked; it was the type of the filesystem holding the link.
  The stored root path stays as given.
- On Windows `snap` names the reparse-point directories it does not walk into (a volume
  mounted into a folder, a junction) in the `mounts_skipped` warning, with or without
  `--one-file-system`; such a folder was one row with no contents and no word. On a run with a
  Windows root the warning reads "... lie on another filesystem or are Windows reparse points (a
  mounted volume, a junction) ...". A directory symbolic link stays a symlink row and is not
  named.

### Changed

- The project is rebuilt from scratch as `sysdelta` (formerly `fingerprint`) on Python 3.15. The
  last state of the old Windows-only `fingerprint` tool is tagged `legacy-2.0.3`.
- The module reference lists every place the code departs from the P1 plan, with the plan line,
  what the code does instead and why, among them that the snapshot readers do not return the
  text `--keep-text-under` kept (`diff`, `show` and `export` do not use it). It also lists the
  behaviour kept as the plan says (temp areas below a root other than the filesystem root are
  not volatile; the `hidden:` line counts hidden groups whatever `--include` shows; one
  directory snapped with and without `--ignore-case` under default labels is two unpaired
  roots) and known behaviour without a warning of its own (an owner or group name that cannot be
  looked up in one snapshot makes every file of that owner or group a `metadata` row; on Windows the
  times of a FAT or exFAT disk may move by an hour across a daylight saving change).
- `diff` pairs the entries whose paths differ only in case by their exact names first, on a root
  that ignores case (Windows, macOS, or `--ignore-case`). A file created or deleted beside a case
  variant is now the one reported: with `a` present, a new `A` is `added` and nothing else. It was
  reported as a change of `a` beside a false `added` or `deleted`, and a name holding the
  separator byte 0x1F could change the row of another file. When one name is left on each side it
  is one entry renamed only in case.
- A rename that changed only the case shows as one row: `metadata` with the changed field `name`
  (unless something else changed too), with the old relative path in the new column
  `old_rel_path` of the diff file, of `export` and of `--json`, and as `(was <old path>)` in `show`.
  The entries below a renamed folder get no row for it. A file whose own name
  changed so, and whose content differs under the same modification time, is `silent` only if it can
  be the same file; when the file ids show another file it is `modified`. The same holds for a file
  whose folder differs in case, unless the same comparison shows that folder as renamed and the
  folder's own file ids do not show another folder: with `D` and `d` both present, or with `D` deleted
  and `d` made anew, an unrelated `d/x` that appears while `D/x` goes is `modified`, not `silent`.
- Snapshots and diffs are schema 4; no older file is read. The message says to take the
  snapshot, or make the comparison, again; for a file a newer sysdelta wrote it says to upgrade.
- A name that a changing directory lists twice is one row of the snapshot, the later one unless
  only the earlier one could be read, and the entries and errors `snap` prints are the counts the
  snapshot holds.
- A character that turns the writing direction (such as U+202E) in the name of a file, key or value is
  printed as its code (`\u202e`), like a control character, so a name cannot show its letters in another order.
- The warning about registry keys that could not be read holds for an administrator too: it says what a run
  without administrator rights cannot read.
- A command that is told to stop deletes its unfinished and private files, says so in one line and
  ends with the signal's exit code: 130 for Ctrl-C, 143 for SIGTERM, 129 for a closed terminal
  (SIGHUP), 149 for Ctrl-Break on Windows. Of further signals only Ctrl-C breaks off the clean-up. A
  signal that was ignored at the start stays ignored, so a command started with `nohup` goes on.
- A command whose reader goes away early (`sysdelta show FILE | head -1`) ends quietly with 141.
- `get_config.cache_clear()` is a method of the loader object rather than an attribute attached
  to a function, and the command tree, the commands and the in-memory adapters are imported at
  module top: no inline type or lint suppression is needed for them.
- The bundled console log level (`lib_log_rich.console_level` in `90-logging.toml`) is
  `WARNING`: without `--json`, `snap`, `diff`, `show` and `export` write only their `Warning:`
  and `Error:` lines on stderr. They also wrote INFO log lines there (`Taking snapshot`,
  `Comparing snapshots`, `Showing a store`, `Exporting a store`), and after a failure a WARN
  line (`Snapshot failed`) beside the `Error:` line; that record is now INFO. `info`, `hello`,
  `config-deploy` and `config-generate-examples` no longer print their INFO lines by default
  either. `LOG_CONSOLE_LEVEL=INFO` or `--set lib_log_rich.console_level=INFO` brings them all
  back. A refused logging setting (a `[lib_log_rich]` value or a `LOG_*` variable lib_log_rich
  does not accept) keeps the level at `WARNING` too: `show` and `export`, which run on with such
  a setting, write no INFO line then, while a valid `LOG_CONSOLE_LEVEL` beside a refused section
  value still applies.
