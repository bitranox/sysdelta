# sysdelta

**This project was called `fingerprint`. It is now `sysdelta`.**

The GitHub repository was renamed in place, so stars, forks and issues are still here, and the old
URL `https://github.com/bitranox/fingerprint` redirects to this one. The last state of the old
Windows-only tool (fingerprint 2.0.3) is kept under the git tag
[`legacy-2.0.3`](https://github.com/bitranox/sysdelta/tree/legacy-2.0.3), and the old
`fingerprint.exe`, `fingerprint_diff.exe` and `fingerprint_filter.exe` downloads stay on the
[releases page](https://github.com/bitranox/sysdelta/releases).

> **Status: being rebuilt.** The new code is not usable yet and is not on PyPI. The sections below
> describe what is planned, so you can see where the project is going. Watch the repository to get
> notified about the first release.

## What sysdelta does

sysdelta records the state of a system, its files and (on Windows) its registry, as a snapshot.
Take one snapshot before something happens and one after, and sysdelta shows exactly what changed:
which files and registry entries were added, deleted or modified.

Typical uses:

- Find out what an installer, an update or a trial version leaves behind on a machine, including
  the "hidden" entries that remember a trial period.
- See what malware or an unknown program changed.
- Check what a configuration tool really did to a system.

With a Process Monitor log recorded at the same time, sysdelta can also tell you which process
made each change.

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
| Hashing restored file times (changing them)    | Files are only read, never modified                          |
| Registry diff and Procmon filter unfinished    | Both are part of the core                                    |
| `.exe` files built by hand with PyInstaller    | `sysdelta.exe` built with Nuitka, with icon and version info |

CSV and JSON Lines remain available as export formats, so you can still sort and filter the
results in Excel or compare them with your own tools.

## Coming soon

**First release**

- `sysdelta snap`: take a snapshot of one or more directories, and of the registry on Windows.
- `sysdelta diff`: compare two snapshots. Every change gets a category: added, deleted, modified,
  metadata only, changed kind (file became directory), and "silent" (content changed while the
  modification time did not, a classic sign of tampering).
- `sysdelta show` and `sysdelta export`: browse a snapshot or a diff, or export it as CSV or
  JSON Lines.
- Offline registry: read the hive files of a Windows installation that is not running, for example
  a Windows disk mounted on Linux or macOS.
- `sysdelta procmon`: match a Process Monitor log (PML or CSV) against a diff and list which
  process caused which change.
- `sysdelta.exe`: a single Windows executable that runs without installing Python.

**After that**

- Stopped virtual machines on Proxmox VE: snapshot a VM's disk directly on the host, without
  starting the VM, for ZFS, LVM, NFS and Ceph storage. Compare a VM snapshot with the current
  state of the VM to see what changed in between.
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
sysdelta procmon changes.sddiff capture.pml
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
