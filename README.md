# sysdelta

<!-- Badges -->
[![CI](https://github.com/bitranox/sysdelta/actions/workflows/default_cicd_public.yml/badge.svg)](https://github.com/bitranox/sysdelta/actions/workflows/default_cicd_public.yml)
[![CodeQL](https://github.com/bitranox/sysdelta/actions/workflows/codeql.yml/badge.svg)](https://github.com/bitranox/sysdelta/actions/workflows/codeql.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://github.com/bitranox/sysdelta/blob/master/LICENSE)
[![PyPI](https://img.shields.io/pypi/v/sysdelta.svg)](https://pypi.org/project/sysdelta/)
[![Code Style: Ruff](https://img.shields.io/badge/Code%20Style-Ruff-46A3FF?logo=ruff&labelColor=000)](https://docs.astral.sh/ruff/)
[![codecov](https://codecov.io/gh/bitranox/sysdelta/branch/master/graph/badge.svg)](https://app.codecov.io/gh/bitranox/sysdelta/tree/master)

You run an installer, and it says "done". It does not say which files it put where, what it wrote
into the registry, or what stays behind when you uninstall it. The same goes for an update, a trial
version, or a program you do not trust.

sysdelta takes a snapshot of the files and the Windows registry before, another one after, and lists
every difference between the two. Give it a Process Monitor log of the time between, and it also
names the program behind most of the changes.

> This project was called `fingerprint` until it was rewritten. Old links redirect here, and the last
> state of the old tool is kept under the tag
> [`legacy-2.0.3`](https://github.com/bitranox/sysdelta/tree/legacy-2.0.3).

## What you can use it for

- See what an installer, an update or an uninstaller
  [changed or left behind](https://github.com/bitranox/sysdelta/blob/master/docs/usage.md#examine-an-installer-step-by-step),
  including the entries that remember a trial period.
- Find out [which program](https://github.com/bitranox/sysdelta/blob/master/docs/usage.md#procmon)
  touched a file or a registry value.
- Check what a configuration tool or an unknown program really did.
- Compare the registry of a Windows disk that is not running, mounted on
  [Linux, macOS or another Windows](https://github.com/bitranox/sysdelta/blob/master/docs/usage.md#snap).

## What it does

sysdelta runs on Windows, Linux and macOS. The live registry exists only on Windows; the registry
files of a Windows disk can be read on all three.

- A snapshot records the content hash, size, times, owner, rights and type of every file, in one
  SQLite file. Memory use stays flat on large disks.
- A diff sorts each change into a category. One of them is `silent`: the content changed, but the
  modification time did not, a classic sign of tampering.
- sysdelta recognises its own traces, such as the first snapshot lying on the examined disk, and
  counts them apart.
- Snapshots, diffs and Process Monitor results can be listed, filtered and exported as CSV or JSON
  Lines.

Good to know before you start:

- It compares two moments. A file that was created and deleted in between leaves no trace in the
  snapshots; only a Process Monitor log knows about it.
- It reads only what your account may read. For a whole Windows system use a terminal opened as
  administrator.
- A snapshot can hold sensitive data, and with `--protected-hives` it holds the password hashes of
  the accounts. Keep it as private as the machine itself.

## Quick start

With [uv](https://docs.astral.sh/uv/) installed:

```bash
uv tool install --managed-python --python 3.15 --exclude-newer "7 days" --exclude-newer-package "sysdelta=false" --exclude-newer-package "lib-cli-exit-tools=false" --exclude-newer-package "lib-layered-config=false" --exclude-newer-package "lib-log-rich=false" --exclude-newer-package "lib-registry=false" --exclude-newer-package "igittigitt=false" --exclude-newer-package "fake-winreg=false" sysdelta
```

It skips packages released in the last seven days, so that a hijacked release has time to be pulled;
sysdelta and the libraries of the same author are exempt. On Windows there is also a
[program that needs no Python](https://github.com/bitranox/sysdelta/blob/master/INSTALL.md#windows-program-no-python-needed).

Try it on a small folder (Linux and macOS):

```bash
mkdir -p sysdelta-demo/data && cd sysdelta-demo
echo one > data/a.txt; echo two > data/b.txt
sysdelta snap --path data -o before.sdsnap
echo changed > data/a.txt; rm data/b.txt; echo new > data/c.txt
sysdelta snap --path data -o after.sdsnap
sysdelta diff before.sdsnap after.sdsnap -o changes.sddiff
sysdelta show changes.sddiff
```

The last command prints this, with the full path in place of `...`:

```text
metadata .../sysdelta-demo/data [ctime_ns,mtime_ns]
modified .../sysdelta-demo/data/a.txt [content_hash,ctime_ns,mtime_ns,size]
deleted .../sysdelta-demo/data/b.txt
added .../sysdelta-demo/data/c.txt
4 of 4 rows
```

## Documentation

- [Installation](https://github.com/bitranox/sysdelta/blob/master/INSTALL.md)
- [Command line](https://github.com/bitranox/sysdelta/blob/master/docs/usage.md), with the Process Monitor guide
- [Configuration](https://github.com/bitranox/sysdelta/blob/master/CONFIG.md)
- [Changelog](https://github.com/bitranox/sysdelta/blob/master/CHANGELOG.md)
- [Security policy](https://github.com/bitranox/sysdelta/blob/master/SECURITY.md)
- [AI stance](https://github.com/bitranox/sysdelta/blob/master/ai-stance.md)
- [AI transparency](https://github.com/bitranox/sysdelta/blob/master/ai-transparency.md)
- [Contributing](https://github.com/bitranox/sysdelta/blob/master/CONTRIBUTING.md) and
  [development](https://github.com/bitranox/sysdelta/blob/master/DEVELOPMENT.md)

## Planned

- Snapshots of stopped virtual machines on Proxmox VE, read from the VM's disk on the host.
- A terminal user interface for browsing a diff.
- A Claude Code skill that runs the workflow and explains the differences.
- The signature status of programs. The option `--signatures` is there, but has no effect yet.

## Coming from fingerprint

The old `fingerprint` (2018) worked only on Windows. sysdelta keeps the idea and shares no code with
it: it cannot read the old CSV files, and its commands are different. The old `fingerprint.exe`,
`fingerprint_diff.exe` and `fingerprint_filter.exe` stay on the
[releases page](https://github.com/bitranox/sysdelta/releases).

Regshot, InstallWatch Pro, SpyMe Tools, RegDiff, WhatChanged, RegFromApp and Uninstaller Pro inspired
it.

## License

[MIT](https://github.com/bitranox/sysdelta/blob/master/LICENSE). The Windows program also contains
Python and the Python packages it uses, under their own licences; their texts are in
`THIRD-PARTY-LICENSES.txt` in the zip.
