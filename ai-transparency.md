# AI transparency

The author and owner of this project is the human, [@bitranox](https://github.com/bitranox).
They decide what sysdelta does and how, and they answer for everything published here. An AI
assistant (Claude, run through the Claude Code CLI) was used as a tool for much of the work under
that direction. This page says where, so you can weigh the work on its merits. The reasoning behind
working this way is in [ai-stance.md](ai-stance.md).

## The human's work

- The problem and the first tool are theirs: `fingerprint`, published in 2018, recorded files and
  registry on Windows and compared two recordings. Its last state is kept under the tag
  `legacy-2.0.3`.
- They decided to write it anew under a new name, for Windows, Linux and macOS, and what the first
  release contains and what waits.
- They made the design decisions, among them: snapshots in a SQLite file instead of CSV; only the
  newest Python that the Nuitka compiler supports; a reader of their own for registry hive files, in
  their library `lib_registry`; both PML and CSV as input from Process Monitor; a Windows program as
  a folder in a zip rather than one self-extracting file, and unsigned for now.
- All code is reviewed by hand.

## Where the AI was used

Under the human's direction it wrote code, tests and documentation, laid out the options with their
upsides and downsides where a decision was needed, reviewed the changes for defects, and ran the
measurements on Linux and Windows that the decisions rest on.

## What has been checked

- `make test`, the gate every change passes: Ruff (lint and format), Pyright in strict mode,
  import-linter, Bandit, pip-audit, and pytest with coverage, including the examples in the source
  modules. It runs on Linux and then runs the test suite on a Windows machine.
- CI runs every night and on request, not on every push, on Linux, macOS and Windows with
  Python 3.15: the same checks, an installation of the built package with pipx and with uv, and the
  Quickstart notebook. CodeQL scans the code once a week.
- End-to-end tests: [tests/test_e2e_workflow.py](tests/test_e2e_workflow.py) runs snapshot, change,
  second snapshot, diff, show and export against real files, one of its tests with every step in a
  process of its own. The stop tests ([tests/test_cli_writer_stopped.py](tests/test_cli_writer_stopped.py),
  [tests/test_cli_procmon_stopped.py](tests/test_cli_procmon_stopped.py)) end running commands with
  real signals. They are part of `make test` and of CI.
- No test records with Process Monitor itself. The log reader is tested with logs the tests build,
  and was compared by hand with real recordings.

## Checking it yourself

- The source is in `src/sysdelta/`; the module map is in
  [docs/systemdesign/module_reference.md](docs/systemdesign/module_reference.md), and the larger
  decisions with their reasons are in [docs/adr/](docs/adr/).
- The [changelog](CHANGELOG.md) and the git history show how it got here.
- Run `make test` and see. If something does not line up, open an issue.

## License

The text and code here are under the MIT License, see [LICENSE](LICENSE). The Windows program also
contains Python and the Python packages it uses, under their own licences.
