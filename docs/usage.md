# Command line

sysdelta has one command per step: `snap` records a state, `diff` compares two recordings, `procmon`
names the programs behind the changes, and `show` and `export` read the files the other three write.

- [Examine an installer, step by step](#examine-an-installer-step-by-step)
- [Files and exit codes](#files-and-exit-codes)
- [snap](#snap), [diff](#diff), [show](#show), [export](#export), [procmon](#procmon)
- [Configuration commands and global options](#configuration-commands-and-global-options)

## Examine an installer, step by step

On Windows, in a terminal opened as administrator, with an existing folder `D:\state` on a disk you do not examine:

```powershell
sysdelta snap --path C:\ --registry -o D:\state\before.sdsnap
# install the software, run the trial, change the setting
sysdelta snap --path C:\ --registry -o D:\state\after.sdsnap
sysdelta diff D:\state\before.sdsnap D:\state\after.sdsnap -o D:\state\changes.sddiff
sysdelta show D:\state\changes.sddiff --category added
```

A snapshot may lie on the disk it examines. `diff` recognises sysdelta's own files and counts them apart. On another
disk they do not touch the examined one at all, which matters when you look for deleted data later.

## Files and exit codes

Snapshots, diffs and kept `procmon` results are SQLite files. The endings `.sdsnap`, `.sddiff` and `.sdproc` used
here are a habit, not a requirement. No command overwrites an existing file unless you give `--force`.

A snapshot holds the names of all files and, if you asked for it, their short texts and the registry. Treat it like
the machine it came from.

| Exit code     | Meaning                                                                                            |
|---------------|----------------------------------------------------------------------------------------------------|
| 0             | done; for `snap` and `diff`: the file was written                                                  |
| 1             | a file could not be read or written, or the output file is there and `--force` was not given       |
| 2             | wrong usage: an unknown option, a missing argument, an input file or directory that does not exist |
| 78            | the configuration is invalid                                                                       |
| 129, 130, 143 | stopped: the terminal was closed, Ctrl-C, or a request to end (SIGTERM)                            |

`diff` ends with 0 whether or not it found changes. A script reads the counts from `--json`.

All five commands take `--json`, which prints one JSON document instead of text, and `-h` or `--help`.

## snap

`sysdelta snap -o FILE` with at least one source: files (`--path` or `--system`), a registry (`--registry`, `--hive` or
`--windows-root`), or both.

| Option                                | What it does                                                                                   |
|---------------------------------------|------------------------------------------------------------------------------------------------|
| `-o`, `--output FILE`                 | the snapshot file to write; required                                                           |
| `--path ROOT`                         | a directory to record, or `LABEL=DIRECTORY`; repeatable                                        |
| `--system`                            | record the whole system instead of `--path` directories                                        |
| `--registry`                          | record the registry of the running Windows                                                     |
| `--protected-hives`                   | with `--registry`, as administrator: include all of SAM and SECURITY                           |
| `--hive NAME=FILE`                    | a registry hive file and the name it gets, such as `HKLM\SOFTWARE=/mnt/c/SOFTWARE`; repeatable |
| `--windows-root DIRECTORY`            | the registry of a Windows that is not running: the directory that holds its Windows folder     |
| `--hash [sha256\|xxh3\|blake3\|none]` | how to hash the content of files; default `sha256`                                             |
| `--max-hash-size SIZE`                | do not hash files larger than SIZE, such as `100M`                                             |
| `--keep-text-under SIZE`              | keep the text of UTF-8 files smaller than SIZE, at most `16M`                                  |
| `--exclude PATTERN`                   | leave files out by a rule in `.gitignore` style; repeatable                                    |
| `--one-file-system`                   | stay on the device of each root                                                                |
| `--ignore-case`, `--no-ignore-case`   | whether two names that differ only in case are the same; default: as the platform does         |
| `--signatures`                        | has no effect yet; the snapshot records that the signature status is unknown                   |
| `--force`                             | replace an existing snapshot file                                                              |

sysdelta only reads the files it examines and does not set their times back.

**The registry of a Windows that is not running** can be read on Linux, macOS and Windows, for example from a mounted
disk:

```bash
sysdelta snap --windows-root /mnt/windows -o disk.sdsnap
```

When that Windows was not shut down cleanly, sysdelta warns that its newest registry changes may be missing.

**With `--protected-hives` the snapshot holds the password hashes of the accounts.** Keep it private. sysdelta copies the
two hives into a private temp folder while it reads them. If the run is killed, delete that folder yourself.

## diff

`sysdelta diff OLD NEW -o FILE` writes every difference to FILE and prints the counts per category.

| Option                                   | What it does                                         |
|------------------------------------------|------------------------------------------------------|
| `-o`, `--output FILE`                    | the diff file to write; required                     |
| `--include [noise\|volatile\|self\|all]` | also count a hidden group in the summary; repeatable |
| `--force`                                | replace an existing diff file                        |

| Category       | Meaning                                                                                        |
|----------------|------------------------------------------------------------------------------------------------|
| `added`        | only in the new snapshot                                                                       |
| `deleted`      | only in the old snapshot                                                                       |
| `modified`     | the content changed                                                                            |
| `silent`       | the content changed, the modification time did not: a classic sign of tampering                |
| `metadata`     | only owner, rights, times or other metadata changed                                            |
| `type_changed` | another kind of entry under the same name, such as a directory that was a file                 |
| `self`         | sysdelta's own files, and the note Windows keeps about the last run of the program that ran it |

Three groups are in the diff file but hidden until `--include` names them: `noise` (only an access time or the last write
of a registry key changed), `volatile` (cache and temp areas) and `self`.

## show

`sysdelta show FILE` lists the rows of a snapshot, a diff or a `procmon` result, one line per row.

| Option                                   | What it does                                                                      |
|------------------------------------------|-----------------------------------------------------------------------------------|
| `--category CATEGORY`                    | only changes of this category; repeatable; for a diff or a result                 |
| `--path GLOB`                            | only rows whose full path matches; `*` also crosses directories                   |
| `--limit N`                              | at most N rows                                                                    |
| `--include [noise\|volatile\|self\|all]` | also show a hidden group; repeatable; for a diff or a result                      |
| `--process NAME`                         | only what this program did, such as `app.exe`; case does not matter; for a result |
| `--unexplained`                          | only changes the log does not explain; for a result                               |

The last line counts the rows shown and the rows that pass the filters.

## export

`sysdelta export FILE --format csv -o OUT` writes all rows, the hidden groups included.

| Option                  | What it does                                                                    |
|-------------------------|---------------------------------------------------------------------------------|
| `--format [csv\|jsonl]` | CSV (UTF-8 with a byte order mark) or JSON Lines, one object per line; required |
| `-o`, `--output OUT`    | the file to write; required                                                     |
| `--force`               | replace an existing output file                                                 |

In CSV a text that a spreadsheet would run as a formula starts with a `'`, and the names of the changed fields are joined
with `;`. The texts kept by `--keep-text-under` are never exported.

## procmon

`sysdelta procmon DIFF LOG...` names the program behind each change of a diff, from logs that
[Process Monitor](https://learn.microsoft.com/sysinternals/downloads/procmon) recorded between the two snapshots.
Reading a log works on Linux, macOS and Windows. Recording one needs Windows and Process Monitor.

| Option                                   | What it does                                                                       |
|------------------------------------------|------------------------------------------------------------------------------------|
| `-o`, `--output FILE`                    | keep the result in FILE for `show` and `export`                                    |
| `--force`                                | replace an existing result file                                                    |
| `--all-events`                           | also list reads and failed attempts                                                |
| `--user SID`                             | the user whose registry the log calls `HKCU`; by default the log and the diff tell |
| `--include [noise\|volatile\|self\|all]` | also report a hidden group of changes; repeatable                                  |

### Record and evaluate

1. Take a snapshot: `sysdelta snap -o before.sdsnap --path C:\work`
2. Start Process Monitor and let it record.
3. Do the thing you want to examine: install the software, run the tool.
4. Stop recording and save all events, as PML. CSV works too, with the default columns and with "Advanced Output" in the
   Filter menu switched off.
5. Take the second snapshot: `sysdelta snap -o after.sdsnap --path C:\work`
6. Compare the two: `sysdelta diff before.sdsnap after.sdsnap -o changes.sddiff`
7. Name the programs: `sysdelta procmon changes.sddiff capture.pml`

The report begins like this (made-up files and programs):

```text
modified C:\work\data.bin (possible)
  app.exe (100) CreateFileMapping x1 00:15:00 .. 00:15:00 UTC
    image path: C:\work\app.exe
    user: PC-ONE\user
    command line: "C:\work\app.exe" --run
added C:\work\report.txt
  app.exe (100) CreateFile x1 00:15:00 .. 00:15:00 UTC
  app.exe (100) WriteFile x1 00:15:00 .. 00:15:00 UTC
modified C:\work\settings.ini
  indexer.exe (200) WriteFile x2 00:15:00 .. 00:15:00 UTC
    command line: indexer.exe --key hunter2

Not explained:
modified C:\work\notes.txt <- not explained
```

**The report and the result hold command lines, and a command line can hold a password**, like the one of `indexer.exe`
above. Mind who can read a file you redirect the report to.

### PML or CSV

Prefer PML. A CSV with the default columns has no command line, no user and no program path, and its times have no date,
so sysdelta cannot leave out what happened before the first snapshot or after the second. Times from a PML are printed in
UTC and say so. Times from a CSV are printed as the log words them, without a time zone.

A recording can be in several files; give them all, such as `log.csv log-1.csv log-2.csv`. Several CSV logs are read in
the order you give them, so give them in the order they were recorded. Mind a pattern such as `log*.csv`: sorted by
ASCII, `log-1.csv` comes before `log.csv`. PML logs are put in order by their times.

### Keep the result

`-o FILE` keeps the result, and `show` and `export` read it:

```bash
sysdelta procmon changes.sddiff capture.pml -o who.sdproc
sysdelta show who.sdproc --process indexer.exe
sysdelta show who.sdproc --unexplained
sysdelta export who.sdproc --format csv -o who.csv
```

`show` repeats the warnings of the run and names the user whose registry the log calls `HKCU`; `export` writes the rows
only.

Without `-o` the result lies in a private file while sysdelta runs and is deleted at the end. Its folder is
`%LOCALAPPDATA%\sysdelta` on Windows, `~/Library/Caches/sysdelta` on macOS and `~/.cache/sysdelta` on Linux (or `sysdelta`
in `$XDG_CACHE_HOME`). On Linux and macOS, closing the terminal ends the run, and it still deletes its file. A run that is
killed cannot. The next run without `-o` removes such files once they are more than a day old.

A killed run with `-o FILE` leaves files called `FILE.<16 hex digits>.partial`, which can hold command lines too. The next
run to the same FILE warns about them and does not delete them, because another run could be writing them; delete them
yourself when none is.

### Whose registry is HKCU

A log calls the registry of the user who ran Process Monitor `HKCU` and does not say who that was; other users appear with
their SID. When the snapshots hold the registry of several users and the log leaves open which of them ran it, the changes
below `HKCU` stay unexplained and a warning lists the possible SIDs: name the right one with `--user SID`. If Process
Monitor ran as a user whose registry is not in the snapshots, such as a separate administrator account, `--user` does not
help, and what that user changed can be credited to a user who is.

### What a log cannot tell

- Changes made while Process Monitor was not recording are listed as not explained.
- A write through a memory map leaves no write event. The program that opened the file that way is listed as `possible`:
  it could have written.
- A program that made a hard link to a file did not write the file. It explains the new name; the changed content of the
  linked file is not explained by it, though the link is listed there.
- When a service did the work for another program, as with many installers, the service is named. The log does not say who
  asked it.
- A log can name a folder or hive differently than the snapshot: the snapshot was taken of a short name such as
  `C:\Users\ALEXAN~1`, of a mapped drive or of a hive file with a name of its own. No event matches then, and a warning
  names the place. Take the snapshots with the path as Process Monitor shows it.

## Configuration commands and global options

These options stand before the command, as in `sysdelta --profile test snap ...`:

| Option                          | What it does                                                      |
|---------------------------------|-------------------------------------------------------------------|
| `--version`                     | print the version                                                 |
| `--traceback`, `--no-traceback` | show the full Python traceback on an error                        |
| `--profile TEXT`                | load the configuration of a named profile                         |
| `--set SECTION.KEY=VALUE`       | override one setting; repeatable                                  |
| `--env-file FILE`               | read this `.env` file instead of searching the parent directories |

`config`, `config-deploy` and `config-generate-examples` show and write the configuration; [CONFIG.md](../CONFIG.md)
describes them with all their options. `info` prints the metadata of the installed package. `hello`, `fail` and `logdemo`
only exercise output, error handling and logging, for developers.
