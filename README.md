# sysdelta

**This project was called `fingerprint`. It is now `sysdelta`.**

The GitHub repository was renamed in place, so stars, forks and issues are still here, and the old
URL `https://github.com/bitranox/fingerprint` redirects to this one. The last state of the old
Windows-only tool (fingerprint 2.0.3) is kept under the git tag
[`legacy-2.0.3`](https://github.com/bitranox/sysdelta/tree/legacy-2.0.3), and the old
`fingerprint.exe`, `fingerprint_diff.exe` and `fingerprint_filter.exe` downloads stay on the
[releases page](https://github.com/bitranox/sysdelta/releases).

> **Status: being rebuilt.** The new code has no release yet and is not on PyPI. "What works now"
> describes what the source code in this repository already does, "Coming soon" what is planned. Watch
> the repository to get notified about the first release.

## What sysdelta does

sysdelta records the state of a system, its files and (on Windows) its registry, as a snapshot.
Take one snapshot before something happens and one after, and sysdelta shows exactly what changed:
which files and registry entries were added, deleted or modified.

Typical uses:

- Find out what an installer, an update or a trial version leaves behind on a machine, including
  the "hidden" entries that remember a trial period.
- See what malware or an unknown program changed.
- Check what a configuration tool really did to a system.

With a log that Process Monitor recorded in the meantime, sysdelta can also name the program behind
most of the changes.

sysdelta runs on Windows, Linux and macOS. The live registry can only be read on Windows, but the
registry files of a Windows disk can be read on all three.

## What changes compared to fingerprint

The old `fingerprint` (2018) worked only on Windows, and several of its parts never worked well.
sysdelta keeps the ideas and starts the code from scratch:

| fingerprint 2.0.3                              | sysdelta                                                     |
|------------------------------------------------|--------------------------------------------------------------|
| Windows only                                   | Windows, Linux and macOS                                     |
| Python 3.6 era, `setup.py`, `requirements.txt` | Python 3.15, installed with `uv` or `pip`                    |
| Snapshots as CSV, everything held in memory    | Snapshots in a SQLite file, memory stays flat on large disks |
| Paths compared case-sensitively                | Case-insensitive where the filesystem is                     |
| Hashing crashed on non-empty files             | SHA-256 by default, xxh3 or BLAKE3 as options                |
| Hashing restored file times (changing them)    | Files are only read, their content and times left alone      |
| Registry diff and Procmon filter unfinished    | Both are part of the core                                    |
| `.exe` files built by hand with PyInstaller    | A Windows build made with Nuitka, no Python needed           |

CSV and JSON Lines remain available as export formats, so you can still sort and filter the
results in Excel or compare them with your own tools.

## What works now

`sysdelta procmon` reads a diff and a log of
[Process Monitor](https://learn.microsoft.com/sysinternals/downloads/procmon), and names the programs
behind the changes. Reading a log works on Linux, macOS and Windows. Recording one needs Windows
and Process Monitor. The commands it builds on, `snap`, `diff`, `show` and `export`, work too.

1. Take a snapshot: `sysdelta snap -o before.sdsnap --path C:\work`
2. Start Process Monitor and let it record.
3. Do the thing you want to examine: install the software, run the tool.
4. Stop recording and save all events, as PML. CSV works too, with the default columns and with
   "Advanced Output" in the Filter menu switched off.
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

Prefer PML. A CSV with the default columns has no command line, no user and no program path, and its
times have no date, so sysdelta cannot leave out what happened before the first snapshot or after the
second. Times from a PML are printed in UTC and say so. Times from a CSV are printed as the log words
them, without a time zone.

A recording can be in several files; give them all, such as `log.csv log-1.csv log-2.csv`. Several CSV logs are read
in the order you give them, so give them in the order they were recorded. Mind a pattern such as
`log*.csv`: sorted by ASCII, `log-1.csv` comes before `log.csv`. PML logs are put in order by their times.

**The report and the result hold command lines, and a command line can hold a password**, like the one
of `indexer.exe` above. Mind who can read a file you redirect the report to.

`-o FILE` keeps the result, and `show` and `export` read it:

```bash
sysdelta procmon changes.sddiff capture.pml -o who.sdproc
sysdelta show who.sdproc --process indexer.exe
sysdelta show who.sdproc --unexplained
sysdelta export who.sdproc --format csv -o who.csv
```

`show` repeats the warnings of the run and names the user whose registry the log calls `HKCU`; `export`
writes the rows only.

Without `-o` the result lies in a private file while sysdelta runs and is deleted at the end. Its
folder is `%LOCALAPPDATA%\sysdelta` on Windows, `~/Library/Caches/sysdelta` on macOS and
`~/.cache/sysdelta` on Linux (or `sysdelta` in `$XDG_CACHE_HOME`). On Linux and macOS, closing the
terminal ends the run, and it still deletes its file. A run that is killed cannot. The next run
without `-o` removes such files once they are more than a day old. A killed run with `-o FILE` leaves files called
`FILE.<16 hex digits>.partial`, which can hold command lines too. The next run to the same FILE warns about them and
does not delete them, because another run could be writing them; delete them yourself when none is.

A log calls the registry of the user who ran Process Monitor `HKCU` and does not say who that was; other
users appear with their SID. When the snapshots hold the registry of several users and the log leaves open
which of them ran it, the changes below `HKCU` stay unexplained and a warning lists the possible SIDs: name
the right one with `--user SID`. If Process Monitor ran as a user whose registry is not in the snapshots,
such as a separate administrator account, `--user` does not help, and what that user changed can be
credited to a user who is.

A log can also name a folder or hive differently than the snapshot: the snapshot was taken of a short name such as
`C:\Users\ALEXAN~1`, of a mapped drive or of a hive file with a name of its own. No event matches then, and a warning
names the place. Take the snapshots with the path as Process Monitor shows it.

What a log cannot tell:

- Changes made while Process Monitor was not recording are listed as not explained.
- A write through a memory map leaves no write event. The program that opened the file that way is
  listed as `possible`: it could have written.
- A program that made a hard link to a file did not write the file. It explains the new name; the changed content
  of the linked file is not explained by it, though the link is listed there.
- When a service did the work for another program, as with many installers, the service is named. The
  log does not say who asked it.

## Coming soon

**First release**

- `sysdelta snap`: take a snapshot of one or more directories (or the whole system with
  `--system`), and of the registry on Windows. Besides a hash of each file's content, it records
  the owner, the permissions and the file type, and with `--signatures` whether a program is
  signed.
- `sysdelta diff`: compare two snapshots. Every change gets a category: added, deleted, modified,
  metadata only, changed kind (file became directory), and "silent" (content changed while the
  modification time did not, a classic sign of tampering). Changes sysdelta causes itself, such
  as the earlier snapshot file now lying on the disk, are recognised and kept out of the results.
  A snapshot can be saved on the disk it examines; saving it to a USB stick or a network share
  keeps the snapshot files off that disk.
- `sysdelta show` and `sysdelta export`: browse a snapshot or a diff, or export it as CSV or
  JSON Lines.
- Offline registry: read the hive files of a Windows installation that is not running, for example
  a Windows disk mounted on Linux or macOS. When Windows was not shut down cleanly, sysdelta warns
  that the newest registry changes may be missing.
- With `--protected-hives` a registry snapshot includes all of SAM and SECURITY, and so the
  password hashes of the accounts: keep such a snapshot private. sysdelta copies the two hives into
  a private temp folder while it reads them. If the run is killed, delete that folder yourself.
- A Windows build that needs no Python: `sysdelta.exe` and its libraries in one folder, shipped as
  a zip. It is a folder rather than a single self-extracting file so that starting it does not
  unpack copies of itself into a temp folder on the machine you are examining.

**After that**

- Stopped virtual machines on Proxmox VE: snapshot a VM's disk directly on the host, without
  starting the VM, on ZFS, LVM, NFS and Ceph storage. BitLocker-encrypted Windows disks work too
  if you have the recovery key. Compare a VM snapshot with the VM's current state to see what
  changed in between.
- A terminal user interface for browsing a diff, filtering it and jumping to the Procmon events
  behind each change.
- A Claude Code skill that runs the snapshot and diff workflow and explains the differences.

The planned command line will look like this (subject to change until the first release):

```bash
sysdelta snap -o before.sdsnap --path C:\ --registry
# ... install the software, run the trial, let the malware run ...
sysdelta snap -o after.sdsnap --path C:\ --registry
sysdelta diff before.sdsnap after.sdsnap -o changes.sddiff
sysdelta show changes.sddiff --category added
```

## Acknowledgement

Inspired by Regshot, InstallWatch Pro, SpyMe Tools, RegDiff, WhatChanged, RegFromApp and
Uninstaller Pro.

## For developers

The project is built on the bitranox Python CLI stack (rich-click, lib_layered_config,
lib_log_rich, bmk). [DEVELOPMENT.md](DEVELOPMENT.md) explains the build and test workflow,
[CONFIG.md](CONFIG.md) the layered configuration, and [CONTRIBUTING.md](CONTRIBUTING.md) how to
contribute.

## License

MIT, see [LICENSE](LICENSE).
