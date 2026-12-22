# Module Reference: Architecture & File Index

## Status

Describes the modules as they are in the source tree. Update it with every change that adds,
moves or removes a module, a CLI option or a public name.

---

## Related Files

### Domain Layer
- `src/sysdelta/domain/behaviors.py`  -  Pure domain functions (greeting)
- `src/sysdelta/domain/enums.py`  -  Type-safe enums (OutputFormat, DeployTarget) and the snapshot vocabulary (EntryKind, HashAlgorithm, HashState, SourceKind, Capability, ExeType, DiffCategory, IncludeGroup, ExportFormat, StoreKind, NoticeCode)
- `src/sysdelta/domain/errors.py`  -  Domain exceptions: ConfigurationError, and the SysdeltaError family (OutputExistsError, StoreFormatError, SchemaVersionError, StoreAccessError, RootMismatchError, DuplicateRootLabelError)
- `src/sysdelta/domain/records.py`  -  Immutable snapshot records: FileRecord (one entry), RootInfo, SnapshotOptions, SnapshotMeta
- `src/sysdelta/domain/paths.py`  -  String-only path rules: match keys, absolute keys, root labels, display paths, sizes, `LABEL=PATH` arguments, `safe_text` and `printable`
- `src/sysdelta/domain/exetype.py`  -  Executable type (PE, ELF, Mach-O, script) from the first bytes of a file
- `src/sysdelta/domain/volatile.py`  -  Volatile-path rule and the default exclude patterns
- `src/sysdelta/domain/acl.py`  -  Readable text of a Linux POSIX ACL extended attribute value
- `src/sysdelta/domain/classify.py`  -  Diff classification of one entry pair, the self rule and the summary counts

### Application Layer
- `src/sysdelta/application/ports.py`  -  Callable Protocol definitions for adapter functions
- `src/sysdelta/application/models.py`  -  Requests, results, plans and the pinned column lists (`SNAPSHOT_COLUMNS`, `DIFF_COLUMNS`) of the stores
- `src/sysdelta/application/snapshot.py`  -  The `take_snapshot` use case: describe the roots, walk them, read content on a thread pool, write in bounded batches

### Adapters Layer
- `src/sysdelta/adapters/config/loader.py`  -  Configuration loading with LRU caching
- `src/sysdelta/adapters/config/deploy.py`  -  Configuration deployment
- `src/sysdelta/adapters/config/display.py`  -  Configuration display (TOML/JSON output, redaction)
- `src/sysdelta/adapters/config/overrides.py`  -  CLI `--set` override parsing and deep-merge
- `src/sysdelta/adapters/config/settings.py`  -  The `[snapshot]` and `[diff]` engine settings, validated strictly (`ConfigurationError` with one `<section>.<key>: <reason>` line per problem)
- `src/sysdelta/adapters/fs/`  -  Filesystem adapters:
  - `__init__.py`  -  Package marker
  - `roots.py`  -  `absolute_path`, root description (case sensitivity, filesystem type, capabilities), the system roots and the host facts
  - `walker.py`  -  The scandir walker: one `FileRecord` per entry, `.gitignore`-style excludes through igittigitt, never following a symlink or junction below a root, and listing a directory only while its path still names the directory it recorded (`DirectoryChangedError` otherwise)
  - `content.py`  -  The content reader: hash, executable type and kept text of one regular file, read once in chunks, stored only when the open file is the walked entry (same inode, `FileReplacedError` otherwise) and its size and mtime match the walk before and after the read (`FileChangedError` otherwise); its text holds at most the walked size, and `ContentReader` gives a read up after the chunk in progress once the run stops (`ReadStoppedError`)
- `src/sysdelta/adapters/store/`  -  SQLite stores:
  - `__init__.py`  -  Package marker
  - `connection.py`  -  The only place that opens SQLite: connection helpers, the URI a store is opened through (`sqlite_file_uri`: a UNC path gets an empty authority), error mapping (`store_error`), output preparation (`prepare_output`, returning the checked `PreparedOutput` the placement takes), the 0600 file mode, the partial-file lifecycle every writer shares (`write_via_partial`, `create_store`, `put_in_place` with its no-replace placement without `--force`, `discard_partial`) and the output-is-an-input refusal (`refuse_output_among`)
  - `snapshot.py`  -  The `.sdsnap` writer (`create_snapshot`) and reader (`open_snapshot`)
  - `diff.py`  -  `diff_snapshots`: pairs two snapshots by root label and `match_key` and writes the `.sddiff` store
  - `view.py`  -  `open_store`: rows of a snapshot or a diff as mappings of the pinned columns, filtered by a `RowQuery`
  - `export.py`  -  `export_store`: every row of a store to CSV or JSON Lines
- `src/sysdelta/adapters/logging/setup.py`  -  lib_log_rich initialization; takes only the `LOG_*` lines of a `.env`, and raises `InvalidLoggingConfigError` for a refused `[lib_log_rich]` value or `LOG_*` variable, after starting logging with its defaults (and without the `LOG_*` variables only when one of them is refused); `check_logging_config` refuses another configuration's logging settings through lib_log_rich's `validate_config`, without touching the running runtime; `run_logdemo` runs lib_log_rich's demo and raises `InvalidLoggingConfigError` for a `LOG_*` variable the demo refuses
- `src/sysdelta/adapters/cli/`  -  CLI adapter package:
  - `__init__.py`  -  Public facade
  - `constants.py`  -  Shared constants
  - `safe_console.py`  -  Encode-safe terminal output; use `safe_console.echo` instead of `click.echo`
  - `exit_codes.py`  -  POSIX exit codes (ExitCode IntEnum)
  - `context.py`  -  Click context helpers (`CLIContext`) and the traceback preference state
  - `config_load.py`  -  Configuration load for the CLI; records a load failure, `require_config` refuses with exit 78, `check_logging` checks the logging settings of a configuration reloaded by `config --profile`, refusing them as the root does
  - `root.py`  -  Root command group
  - `main.py`  -  Entry point
  - `typed_click.py`  -  Strictly typed wrappers for rich_click's `option`, `argument`, `version_option` and `get_current_context`
  - `envelope.py`  -  The `--json` envelope and the `Warning:`/`Error:` lines the snapshot commands share; `emit_rows` streams a row listing
  - `commands/snap.py`  -  snap command
  - `commands/diff.py`  -  diff command (and the `--include` choices `show` shares)
  - `commands/show.py`  -  show command
  - `commands/export.py`  -  export command
  - `commands/info.py`  -  info, hello, fail commands
  - `commands/config.py`  -  config, config-deploy, config-generate-examples commands
  - `commands/logging.py`  -  logdemo command

### Adapters Layer (In-Memory / Testing)
- `src/sysdelta/adapters/memory/__init__.py`  -  Public facade + Protocol conformance assertions
- `src/sysdelta/adapters/memory/config.py`  -  In-memory config adapters
- `src/sysdelta/adapters/memory/logging.py`  -  In-memory logging (a quiet lib_log_rich runtime for tests)

### Composition Layer
- `src/sysdelta/composition/__init__.py`  -  Wires adapters to ports

### Entry Points
- `src/sysdelta/entry.py`  -  Console-script entry point; wires production services before invoking the CLI
- `src/sysdelta/__main__.py`  -  Thin shim for `python -m`
- `src/sysdelta/__init__.py`  -  Public API exports
- `src/sysdelta/__init__conf__.py`  -  Package metadata constants

### Configuration Defaults
- `src/sysdelta/adapters/config/defaultconfig.toml`  -  Base defaults
- `src/sysdelta/adapters/config/defaultconfig.d/40-layered-config.toml`  -  lib_layered_config integration docs
- `src/sysdelta/adapters/config/defaultconfig.d/50-snapshot.toml`  -  `[snapshot]` and `[diff]` engine defaults (see CONFIG.md)
- `src/sysdelta/adapters/config/defaultconfig.d/90-logging.toml`  -  Logging defaults

### Tests
- `conftest.py` (repository root)  -  The two configuration-layer redirects; at the root so they also reach the doctests `--doctest-modules` collects from `src/`
- `tests/conftest.py`  -  Shared fixtures (see Test Fixtures below)
- `tests/layer_roots.py`  -  The environment variables that place each configuration layer, shared by both conftests and the subprocess tests
- `tests/fs_walk_helpers.py`  -  Helpers of the walker tests: describe a `tmp_path` root and walk it
- `tests/snapshot_factory.py`  -  Builds `.sdsnap` files with exactly the records a test states, through the production writer
- `tests/rss_probe.py`  -  Measures the peak resident memory of one command in a child process
- `tests/toml_files.py`  -  Reads a TOML file in the tests, on every interpreter the CI matrix runs
- `tests/test_application_models.py`  -  Checks the application data classes make on the values they are built with
- `tests/test_behaviors.py`  -  Domain function tests
- `tests/test_cache_effectiveness.py`  -  Configuration loading returns consistent (cached) results
- `tests/test_cli_config.py`  -  `config`, `config-deploy`, `config-generate-examples` commands
- `tests/test_cli_config_errors.py`  -  A configuration that cannot be loaded: who reports it, and who still runs
- `tests/test_cli_core.py`  -  Traceback, main entry, help, hello, fail, info, unknown command
- `tests/test_cli_diff.py`  -  `diff` through the real CLI on snapshots the real `snap` took
- `tests/test_cli_docstring_examples.py`  -  Runs the doctest in every command callback's docstring
- `tests/test_cli_env_file.py`  -  `--env-file` path passing, validation and value override
- `tests/test_cli_exit_codes.py`  -  Exit codes through the CLI
- `tests/test_cli_export.py`  -  `export` through the real CLI
- `tests/test_cli_main_exit.py`  -  Exit codes and stderr through the real `main()` entry point
- `tests/test_cli_overrides.py`  -  `--set` through the CLI
- `tests/test_cli_show.py`  -  `show` through the real CLI
- `tests/test_cli_snap.py`  -  `snap` through the real CLI with the real filesystem and store adapters
- `tests/test_cli_validation.py`  -  Profile name validation
- `tests/test_config_layer_isolation.py`  -  The suite never reads the app, host or user configuration layer of the machine it runs on
- `tests/test_config_overrides.py`  -  `--set` parsing tests
- `tests/test_coverage_database.py`  -  A pytest run leaves every coverage database it did not create alone
- `tests/test_declared_dependencies.py`  -  Every third-party module imported at run time is a declared dependency
- `tests/test_deploy_mode_safety.py`  -  `--dir-mode`/`--file-mode` literal, range and safety checks
- `tests/test_deploy_permissions.py`  -  `config-deploy` permission options
- `tests/test_display.py`  -  Config display formatting tests
- `tests/test_domain_acl.py`  -  Readable text of a POSIX ACL extended attribute value
- `tests/test_domain_classify.py`  -  Diff classification of one entry pair, the self rule and the summary counts
- `tests/test_domain_exetype.py`  -  Executable type detection from a file's first bytes
- `tests/test_domain_paths.py`  -  String-only path rules: keys, labels, display paths, sizes, root arguments, printable names
- `tests/test_domain_records.py`  -  Pinned enum values, record defaults, immutability and the error hierarchy
- `tests/test_domain_volatile.py`  -  Volatile-path rule and the pinned default exclude patterns
- `tests/test_e2e_workflow.py`  -  The whole workflow: snap, change the tree, snap again, diff, show and export
- `tests/test_enums.py`  -  Domain enum tests
- `tests/test_errors.py`  -  Domain error types
- `tests/test_free_threaded.py`  -  On a free-threaded build the CLI runs with the GIL off
- `tests/test_fs_content.py`  -  The content reader: hash, executable type and kept text of one regular file
- `tests/test_fs_excludes.py`  -  Exclude rules of the walker: `.gitignore` syntax, the default rules and case folding
- `tests/test_fs_roots.py`  -  Root description, absolute paths and the system roots
- `tests/test_fs_walker.py`  -  The scandir walker: rows, metadata, errors and memory
- `tests/test_logging.py`  -  Logging configuration model
- `tests/test_logging_dotenv_isolation.py`  -  Only `LOG_*` lines of a `.env` reach the environment; an invalid `[lib_log_rich]` section or `LOG_*` variable is a configuration failure that leaves logging running
- `tests/test_memory_bounds.py`  -  Peak memory of snap, diff, show and export does not grow with the size of the tree (two tree sizes)
- `tests/test_memory_logging.py`  -  Testing-composition logging runtime and the per-test logging reset
- `tests/test_metadata.py`  -  Package metadata and PEP 561 marker tests
- `tests/test_metadata_sync.py`  -  `__init__conf__` constants stay in sync with `pyproject.toml`
- `tests/test_module_entry.py`  -  `python -m` entry tests
- `tests/test_packaging.py`  -  The source distribution carries the package, its tests and its docs, and nothing else
- `tests/test_permission_defaults.py`  -  `config-deploy` hands permissions to lib_layered_config: `--set` overrides, `.env` and deployed destinations never decide a mode, refusals exit 78
- `tests/test_platform_markers.py`  -  The `os_*` markers skip a test off its platform
- `tests/test_ports.py`  -  Protocol conformance tests
- `tests/test_property_overrides.py`  -  Property-based `--set` override tests
- `tests/test_quickstart_notebook.py`  -  The Quickstart notebook installs a checkout whatever its path looks like
- `tests/test_reset_git_history.py`  -  `reset_git_history.sh` publishes the whole project tree, untracked files included
- `tests/test_safe_console.py`  -  Legacy-codepage output tests, plus the guard forbidding direct `click.echo`
- `tests/test_settings.py`  -  The `[snapshot]` and `[diff]` engine settings
- `tests/test_settings_dotenv_numbers.py`  -  Digit-only `.env` values reach every text setting as the text the operator wrote
- `tests/test_snapshot_use_case.py`  -  The `take_snapshot` use case, driven through its ports with small fakes
- `tests/test_store_diff.py`  -  The `.sddiff` store: pinned schema and the diff rules, on snapshots built with exact records
- `tests/test_store_snapshot.py`  -  The `.sdsnap` store: pinned schema, writer, reader and the output refusals
- `tests/test_store_view.py`  -  The store view: rows of a `.sdsnap` or `.sddiff` file as pinned mappings, filtered as asked

---

## Architecture

### Layer Assignments

| Directory/Module    | Layer       | Responsibility                                                         |
|---------------------|-------------|------------------------------------------------------------------------|
| `domain/`           | Domain      | Pure logic  -  no I/O, logging, or frameworks                          |
| `application/`      | Application | Protocol definitions, data models and the `take_snapshot` use case     |
| `adapters/config/`  | Adapters    | Configuration loading, deployment, display, engine settings            |
| `adapters/logging/` | Adapters    | lib_log_rich initialization                                            |
| `adapters/fs/`      | Adapters    | Root description, directory walk, file content (hash, type, text)      |
| `adapters/store/`   | Adapters    | SQLite snapshot and diff stores, the store view, CSV/JSON Lines export |
| `adapters/cli/`     | Adapters    | Click CLI framework integration                                        |
| `adapters/memory/`  | Adapters    | In-memory implementations for testing                                  |
| `composition/`      | Composition | Wires adapters to ports                                                |

### Import Enforcement

Layer boundaries enforced via `import-linter` contracts in `pyproject.toml`:
- **Domain is pure**: Cannot import from adapters or composition
- **Clean Architecture layers**: Validates dependency direction (composition -> adapters -> application -> domain)

Run `lint-imports` to verify compliance.

---

## Exit Codes

POSIX-conventional exit codes defined in `adapters/cli/exit_codes.py`:

| Code | Name                | Usage                                                                                                    |
|------|---------------------|----------------------------------------------------------------------------------------------------------|
| 0    | `SUCCESS`           | Command completed successfully                                                                           |
| 1    | `GENERAL_ERROR`     | Unhandled exception, general failure                                                                     |
| 2    | `FILE_NOT_FOUND`    | File not found; also click's usage error (bad option value, malformed `--set`, invalid `--profile` name) |
| 13   | `PERMISSION_DENIED` | Cannot write to target directory                                                                         |
| 22   | `INVALID_ARGUMENT`  | Invalid CLI argument or section not found                                                                |
| 78   | `CONFIG_ERROR`      | Configuration missing, not loadable or invalid                                                           |
| 110  | `TIMEOUT`           | Operation timed out                                                                                      |
| 130  | `SIGNAL_INT`        | Interrupted (SIGINT/Ctrl+C)                                                                              |
| 141  | `BROKEN_PIPE`       | The reader of stdout went away (`sysdelta show FILE \| head -1`) before all output was written           |
| 143  | `SIGNAL_TERM`       | Terminated (SIGTERM)                                                                                     |

The snapshot commands `snap`, `diff`, `show` and `export` use four of these:

| Code | Meaning for `snap`, `diff`, `show`, `export`                                                                                                                                               |
|------|--------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| 0    | The file was written (`snap`, `diff`, `export`) or listed (`show`)                                                                                                                         |
| 1    | An operational failure: a refused or existing output, a file that is not a sysdelta store, a store that cannot be created or read, an I/O error                                            |
| 2    | A usage error: unknown option, bad value, missing or conflicting options, a missing input file, a `--path` that is empty or not a directory, a diff-only option given to `show` a snapshot |
| 78   | An invalid `[snapshot]` or `[diff]` configuration value, or a configuration that did not load (`snap` and `diff` only; `show` and `export` read no configuration)                          |

Entries `snap` could not read do not change its exit code: each is stored with the exception's
class name in its `error` column, counted per root, and reported by one `entry_errors` warning.
A directory whose listing fails part way keeps the entries read before the failure, and its own
row carries the error.
Every command ends with 141 and nothing on stderr when the reader of its stdout goes away
before all output was written (`sysdelta show FILE | head -1`): `adapters/cli/main.py` flushes
stdout and stderr once more at the process boundary, so output still in the buffer cannot fail
in the interpreter's own exit flush. A run that already failed keeps its code when only that
last flush meets the gone reader.
An interrupt keeps the mapping of the root command (130 for Ctrl+C); the partial output file is
removed. A file a worker thread is reading when Ctrl+C arrives is given up after the chunk in
progress (`read_chunk_bytes`), so the interrupt takes effect after at most one more chunk per
worker, whatever the size of the file.

### The `--json` envelope

With `--json`, `snap`, `diff`, `show` and `export` write one JSON document followed by a newline
to stdout, and nothing else:

```json
{"ok": true, "command": "diff", "data": {...}, "warnings": [{"code": "unpaired_root", "message": "..."}]}
{"ok": false, "command": "diff", "error": {"type": "OutputExistsError", "message": "..."}, "warnings": []}
```

`error.type` is the exception's class name. Warning codes are `output_inside_root`,
`signatures_unavailable`, `mounts_skipped`, `entry_errors` (from `snap`, in that order) and `options_differ`,
`unpaired_root` (from `diff`, in that order: one `options_differ` when the snapshots were taken with different
options, then one `unpaired_root` per root label present in one snapshot only, in ascending label order). Without
`--json`, each warning is one `Warning: <message>` line on stderr and a failure is one
`Error: <message>` line on stderr. A usage error (exit 2) and a configuration error (exit 78)
are plain text on stderr with an empty stdout, with or without `--json`. `show --json` streams
its rows into the document; if reading fails part-way, stdout holds an unfinished document, the
error goes to stderr and the exit code is 1.

---

## CLI Commands

### Root Command

**Command:** `sysdelta`

| Option                         | Description                                 |
|--------------------------------|---------------------------------------------|
| `--version`                    | Show version and exit                       |
| `--traceback / --no-traceback` | Show full Python traceback on errors        |
| `--profile NAME`               | Load configuration from a named profile     |
| `--set SECTION.KEY=VALUE`      | Override configuration setting (repeatable) |
| `--env-file PATH`              | Explicit `.env` file path                   |
| `-h, --help`                   | Show help and exit                          |

### info

Print resolved package metadata.

**Exit codes:** 0

### hello

Emit canonical greeting (`"Hello World"`).

**Exit codes:** 0

### fail

Trigger intentional `RuntimeError` for testing error handling.

**Exit codes:** 1

### config

Display merged configuration from all sources.

| Option                   | Description                    |
|--------------------------|--------------------------------|
| `--format [human\|json]` | Output format (default: human) |
| `--section NAME`         | Show only specific section     |
| `--profile NAME`         | Override the root's profile    |

**Exit codes:** 0, 2 (usage error), 22 (section not found), 78 (configuration not loadable)

### config-deploy

Deploy default configuration to system or user directories.

| Option                             | Description                                                      |
|------------------------------------|------------------------------------------------------------------|
| `--target [app\|host\|user]`       | Target layer(s)  -  required, repeatable                         |
| `--force`                          | Replace differing files, keeping the old one as `<name>.bak`     |
| `--profile NAME`                   | Deploy to profile subdirectory                                   |
| `--permissions / --no-permissions` | Set Unix permissions (default: `enabled` from the configuration) |
| `--dir-mode MODE`                  | Directory mode for every target (octal)                          |
| `--file-mode MODE`                 | File mode for every target (octal)                               |

**Exit codes:** 0, 1, 2 (usage error, including a refused `--dir-mode`/`--file-mode` or `--profile` name, and `--no-permissions` together with a mode), 13 (permission denied), 78 (lib_layered_config refused the permission settings: a configured one, which both `--dir-mode` and `--file-mode` or `--no-permissions` deploy past, or a `--set` of `lib_layered_config.default_permissions`)

### config-generate-examples

Generate example configuration files.

| Option              | Description                   |
|---------------------|-------------------------------|
| `--destination DIR` | Target directory  -  required |
| `--force`           | Overwrite existing files      |

**Exit codes:** 0, 1

### logdemo

Run logging demonstration.

| Option         | Description                                                                                                        |
|----------------|--------------------------------------------------------------------------------------------------------------------|
| `--theme NAME` | Logging theme: one of lib_log_rich's `ConsoleTheme` values, `classic`, `dark`, `neon`, `pastel` (default: classic) |

The demo runs lib_log_rich's own demo runtime: it does not read the configuration, so a
`--set lib_log_rich.*` value changes nothing in it, while a `LOG_*` variable does.

**Exit codes:** 0, 2 (an unknown `--theme`), 78 (a `LOG_*` variable lib_log_rich refuses, with lib_log_rich's own line, as `config` writes it)

### Output files of snap, diff and export

`snap`, `diff` and `export` make every path they receive absolute (`os.path.abspath`, no symlink
followed), write to a partial file of their own, `<output>.<random hex>.partial`, created
exclusively in the output's directory, and rename it onto the output only when complete; on any
failure only that partial file is removed and an earlier output stays as it was. Two runs on one
output each write their own partial file. With `--force` the last rename wins. Without it the
rename never replaces a file that appeared at the output during the run (another run's, another
program's): it is refused with `OutputExistsError` (exit 1), that file stays as it was and the
partial file is removed, so of two runs the first to finish keeps the output. The refusal is
part of the placement itself: on Windows the move does not replace an existing name, on POSIX
the file gets the output name by `link`, which refuses a taken name, and then loses its partial
name. On a file system without hard links (FAT, exFAT, many SMB shares) `link` fails; there the
output name is checked and then renamed onto, and a file created between the check and the
rename, a window of a few system calls, is still replaced. A partial file left by a
crashed run is never removed by another run. The written file is
mode 0600 on POSIX. A store on a UNC path (`\\server\share\...`, an administrative share such as
`\\localhost\C$\...` included), written or read, is opened through `file:////server/share/...`:
`Path.as_uri()` puts the server in the URI authority, which SQLite refuses (and drops when it is
`localhost`), while an empty authority hands the Windows build the path `//server/share/...`,
which it opens as the UNC path. `snap` never records its own output or partial file: the walker leaves out
an entry with the same name (case-folded on a case-insensitive root) in the same directory, the
directory compared by device and inode, so an output spelled through a symlink into a root is
left out too. Before writing, the output is refused (exit 1):

- when it is a directory, or exists and is not a regular file (a FIFO, a device node, a socket),
  with or without `--force`;
- when it exists, a symbolic link whose target is missing included, and `--force` is not given
  (`OutputExistsError`);
- for `diff` and `export`, when it is one of the command's own input stores, with or without
  `--force`.

### snap

Take a snapshot of directory trees (`--path`) or of the whole system (`--system`) into one
`.sdsnap` file. Every entry gets its metadata; a regular file also gets a content hash, its
executable type and, below `--keep-text-under`, its text when it is valid UTF-8 without a NUL
character. The text is kept whether or not the file is hashed: a file over `--max-hash-size`
but under `--keep-text-under` gets `hash_state` `skipped_size` and its text. The text holds at
most the file's walked size: a read that returns more (the file grew, or a `/proc` file reports
size 0) keeps no text. A file that is not hashed is read only as far as its text needs.

| Option                                | Description                                                                                |
|---------------------------------------|--------------------------------------------------------------------------------------------|
| `-o, --output FILE`                   | The snapshot file to write  -  required                                                    |
| `--path ROOT`                         | A directory to snapshot, or `LABEL=DIRECTORY`; repeatable                                  |
| `--system`                            | Snapshot the whole system instead of `--path` roots                                        |
| `--hash [sha256\|xxh3\|blake3\|none]` | The content hash; `none` records no hash (default: `sha256`)                               |
| `--max-hash-size SIZE`                | Do not hash files larger than SIZE (e.g. `100M`)                                           |
| `--keep-text-under SIZE`              | Keep the text of UTF-8 files smaller than SIZE, hashed or not, at most `16M`               |
| `--exclude PATTERN`                   | A `.gitignore`-style rule; repeatable                                                      |
| `--one-file-system`                   | Stay on the device of each root                                                            |
| `--ignore-case / --no-ignore-case`    | Treat names as case-insensitive or sensitive; default: the platform's rule                 |
| `--signatures`                        | Record signature status (not available yet: a warning, and the field stays not comparable) |
| `--force`                             | Replace an existing snapshot file                                                          |
| `--json`                              | Print one JSON document instead of text                                                    |

Exactly one of `--path` and `--system` is required. A SIZE is ASCII digits with an optional
ASCII `K`, `M` or `G` suffix in either case (powers of 1024); anything else, U+212A KELVIN SIGN
included, is a usage error naming the option. A root's label is the text before the first `=` when it matches
`[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}`, else the root's absolute path (with `/` separators,
case-folded on a case-insensitive root); two roots with one label are a
usage error. `diff` pairs roots by label, so give a root the same label in both snapshots.
The platform's case rule is case-insensitive on Windows and macOS, case-sensitive elsewhere.

`--system` covers `/` on POSIX (with `--one-file-system` implied) and the root of every fixed
drive on Windows. Every root skips `/pagefile.sys`, `/hiberfil.sys`, `/swapfile.sys` and
`/swapfile`; a root at `/` also skips `/proc/`, `/sys/`, `/dev/` and `/run/`. Exclude rules are
case-folded on a case-insensitive root. On Windows an exclude rule always matches without regard
to case, even on a root taken with `--no-ignore-case`: igittigitt matches through wcmatch, which
ignores case there and has no switch for it.

Content is read by `[snapshot] hash_workers` threads, with at most twice that many files read
ahead, and fewer when the files read ahead could keep more than 64 MiB of text together; on
Linux a file is opened with
`O_NOATIME` where the kernel allows it, so reading it does not change its access time. A file
is hashed only while it is the entry the walk recorded: the open file must have the recorded
inode (else the error `FileReplacedError`) and the recorded size and mtime, at the open and
after the read (else `FileChangedError`); such a row holds no hash and no text. Entries
are written in batches of `[snapshot] batch_rows`, and a batch is also written once its kept
text reaches 64 MiB, whichever comes first.

Warnings: `output_inside_root` (the output's real location, symlinks resolved, lies below the
real location of a scanned root, so writing it changes what is examined), `signatures_unavailable`, `mounts_skipped` (with `--one-file-system`, or `--system`
on POSIX: N directories lie on another filesystem; each is recorded as a row but nothing below
it is, and the warning names the first three), `entry_errors` (N entries could not be read).

Human output, for example:

```text
Snapshot written: /tmp/demo/before.sdsnap
  data: 4 entries, 0 errors
```

`--json` data: `output`, `hash`, `started_utc`, `finished_utc`, `entries`, `errors`, and `roots`
(each with `label`, `os_path`, `source_kind`, `fs_type`, `case_insensitive`, `capabilities`,
`entries`, `errors`).
`label` and `os_path` are in the stored (`safe_text`) form, the same text `show --json` gives for
that root.

**Exit codes:** 0, 1, 2, 78

### diff

Compare snapshot OLD with snapshot NEW and write every difference to a `.sddiff` file.

| Option                                   | Description                                                                  |
|------------------------------------------|------------------------------------------------------------------------------|
| `OLD`, `NEW`                             | The two snapshot files  -  required; one that is not a file is a usage error |
| `-o, --output FILE`                      | The diff file to write  -  required                                          |
| `--include [noise\|volatile\|self\|all]` | Also count a hidden group in the summary; repeatable                         |
| `--force`                                | Replace an existing diff file                                                |
| `--json`                                 | Print one JSON document instead of text                                      |

Every difference is stored in one category: `added`, `deleted`, `modified` (content differs,
mtime too, or the mtime of either side is unknown), `silent` (content differs, mtime known on
both sides and the same), `metadata`, `type_changed` or `self` (the tool's own output files and
the times of their parent directories). Three groups are hidden
from the summary unless `--include` names them: `noise` (a metadata change of the access time
alone), `volatile` (cache and temp areas, such as `/tmp/` or `/var/cache/` below a filesystem
root, or a `.cache` directory anywhere) and `self`. The diff file holds every row whatever
`--include` says.

Two snapshots taken with different options give one `options_differ` warning naming them:
`hash_algorithm`, then every recorded snapshot option in declaration order (`excludes` compared in
order), as `domain.records.differing_options` lists them. The diff itself is unchanged; the warning
says that an entry one snapshot left out and the other recorded is reported as `added` or
`deleted`.

Roots are paired by label. A label present in one snapshot only gives an `unpaired_root`
warning and all its entries as `added` or `deleted`. A label captured case-insensitive in one
snapshot and case-sensitive in the other is refused (`RootMismatchError`, exit 1). Fields of a
capability only one root has are listed in that root's `not_comparable` and never reported as a
change; `content_hash` is listed there when the snapshots used different hash algorithms or
`none`.

Human output, for example:

```text
Diff written: /tmp/demo/changes.sddiff
added        1
deleted      1
modified     1
silent       0
metadata     2
type_changed 0
self         0
hidden: self 0, noise 0, volatile 0
```

`--json` data: `output`, `changes` (every stored row), `summary` (visible count per category),
`hidden` (`noise`, `volatile`, `self` totals), `roots` (`label`, `paired`, `not_comparable`).

**Exit codes:** 0, 1, 2, 78

### show

List the rows of FILE, a snapshot or a diff (told apart by the file's content, not its name),
one line per row.

| Option                                                                        | Description                                             |
|-------------------------------------------------------------------------------|---------------------------------------------------------|
| `FILE`                                                                        | A `.sdsnap` or `.sddiff` file  -  required, must exist  |
| `--category [added\|deleted\|modified\|silent\|metadata\|type_changed\|self]` | Only rows of this diff category; repeatable             |
| `--path GLOB`                                                                 | Only rows whose full path matches GLOB; `*` crosses `/` |
| `--limit N`                                                                   | Show at most N rows (N >= 1)                            |
| `--include [noise\|volatile\|self\|all]`                                      | Also show a hidden diff group; repeatable               |
| `--json`                                                                      | Print one JSON document instead of text                 |

`--category` and `--include` apply to a diff only; given for a snapshot they are a usage error.
`--path` is matched case-folded on a case-insensitive root. A snapshot line is `<kind> <path>`, a
diff line `<category> <path> [<changed fields>]`; the last line counts the rows shown and the
rows that pass the filters:

```text
modified /tmp/demo/data/a.txt [content_hash,ctime_ns,mtime_ns,size]
1 of 1 rows
```

`--json` data: `kind` (`snapshot` or `diff`), `total`, `shown`, `rows` (objects with the columns
of the file format below; `changed` is a list).

**Exit codes:** 0, 1, 2

### export

Write every row of FILE, a snapshot or a diff, to OUT as CSV or JSON Lines. Every row is written,
the hidden diff groups included; kept text content is never exported.

| Option                  | Description                                                                             |
|-------------------------|-----------------------------------------------------------------------------------------|
| `FILE`                  | A `.sdsnap` or `.sddiff` file  -  required, must exist                                  |
| `--format [csv\|jsonl]` | `csv` (UTF-8 with a byte order mark) or `jsonl` (one JSON object per line)  -  required |
| `-o, --output OUT`      | The file to write  -  required                                                          |
| `--force`               | Replace an existing output file                                                         |
| `--json`                | Print one JSON document instead of text                                                 |

CSV uses the column names as its header, an empty field for a missing value, `;` to join the
`changed` field names, and puts a `'` before a text value that starts with `=`, `+`, `-`, `@`, a
tab or a carriage return, so a spreadsheet does not run it as a formula. JSON Lines has one
object per line, keys in column order. Human output: `Exported <N> rows to <OUT>`. `--json`
data: `output`, `format`, `kind`, `rows` (the count).

**Exit codes:** 0, 1, 2

---

## Snapshot and diff file format

Both are SQLite databases (ADR 0002), told apart by `PRAGMA application_id`. A reader refuses a
file whose application id is not the expected one (`StoreFormatError`) or whose
`PRAGMA user_version` it does not know (`SchemaVersionError`). Every column of every row read
from either kind is checked against its type and vocabulary; a row holding a value its column
cannot hold stops `show`, `diff` or `export` with `StoreFormatError` naming the row kind and
column (`invalid entry row: ...`, `invalid change row: <column> ...`). A change row whose
`root` has no row in the diff's `roots` table stops `show` and `export` the same way
(`invalid change row: root ... has no roots row`).

### Snapshot (`.sdsnap`)

`application_id` 1396986673 (ASCII `SDS1`), `user_version` 1.

- `meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)`, keys: `format` (`sdsnap`),
  `schema_version`, `tool_version`, `host`, `os` (`sys.platform`), `os_release`, `started_utc`,
  `finished_utc` (`YYYY-MM-DDTHH:MM:SS.ffffffZ`), `hash_algorithm`, `atime_policy`
  (`o_noatime_where_permitted` on Linux, else `not_guaranteed`), `options` (JSON:
  `max_hash_size`, `keep_text_under`, `one_file_system`, `signatures`, `excludes`, `system`),
  `self_paths` (JSON list: the output and this run's partial file name).
- `roots`: `root_id`, `label` (unique), `source_kind` (`live` or `path`), `os_path`, `fs_type`,
  `case_insensitive`, `capabilities` (JSON list), `entries`, `errors`.
- `files`, primary key `(root_id, match_key)`: `match_key`, `rel_path` (`/` separators, `.` for
  the root itself), `kind` (`file`, `dir`, `symlink`, `other`), `size`, `mode`, `uid`, `gid`,
  `owner`, `grp`, `win_attributes`, `reparse_tag`, `link_target`, `file_id`, `name_key`,
  `nlink`, `mtime_ns`, `ctime_ns`, `atime_ns`, `birth_ns` (integer nanoseconds; NULL for a time
  outside the signed 64-bit range), `acl_hash`,
  `acl_text`, `exe_type` (`pe`, `elf`, `macho`, `script`), `signature`, `hash_state` (`hashed`,
  `disabled`, `skipped_size`, `not_applicable`, `error`), `content_hash`, `text_content`,
  `error`. A field the root's source cannot provide is NULL. `text_content` is written by `snap`
  only; `diff`, `show` and `export` never read it.

`match_key` is `rel_path`, case-folded on a case-insensitive root. Two entries of one root that
share a key keep both: the smallest by `(rel_path, file_id, name_key)` holds the plain key, the
others get the key followed by `\x1f` and their `rel_path` (and, for further entries with that
`rel_path`, `\x1f` and their `file_id` and `name_key`).

### Diff (`.sddiff`)

`application_id` 1396982833 (ASCII `SDD1`), `user_version` 1.

- `meta`, keys: `format` (`sddiff`), `schema_version`, `tool_version`, `created_utc`,
  `old_snapshot` and `new_snapshot` (JSON: `path`, `host`, `started_utc`, `finished_utc`,
  `hash_algorithm`, `tool_version`), `self_paths` (JSON list: the union of both snapshots'
  `self_paths`).
- `roots`: `label` (primary key), `old_os_path`, `new_os_path` (NULL on the side that lacks the
  root), `case_insensitive`, `not_comparable` (JSON list of capability names, plus
  `content_hash`).
- `changes`, unique `(root, match_key)`, indexed by `category`: `change_id`, `root`,
  `match_key`, `rel_path`, `path` (the full path in the root's spelling), `category`, `noise`,
  `volatile`, `changed` (JSON list of the differing field names), `old_kind`, `new_kind`,
  `old_size`, `new_size`, `old_mtime_ns`, `new_mtime_ns`, `old_hash`, `new_hash`.

### Exported columns

`show` and `export` read the columns `SNAPSHOT_COLUMNS` and `DIFF_COLUMNS` of
`application/models.py`. A snapshot row: `root` (the label), `path`, `rel_path`, `kind`, `size`,
`mode`, `uid`, `gid`, `owner`, `group`, `win_attributes`, `reparse_tag`, `link_target`,
`file_id`, `nlink`, `mtime_ns`, `ctime_ns`, `atime_ns`, `birth_ns`, `acl_hash`, `acl_text`,
`exe_type`, `signature`, `hash_state`, `content_hash`, `error`. A diff row: `root`, `path`,
`rel_path`, `category`, `noise`, `volatile`, `changed`, `old_kind`, `new_kind`, `old_size`,
`new_size`, `old_mtime_ns`, `new_mtime_ns`, `old_hash`, `new_hash`.

---

## Profile Validation

Profile names (`--profile` option) are validated using `lib_layered_config.validate_profile_name()`.

### validate_profile()

**Location:** `adapters/config/loader.py`

```python
def validate_profile(profile: str, max_length: int | None = None) -> None:
    """Validate profile name using lib_layered_config."""
```

| Parameter    | Type          | Default  | Description                                 |
|--------------|---------------|----------|---------------------------------------------|
| `profile`    | `str`         | required | Profile name to validate                    |
| `max_length` | `int \| None` | 64       | Maximum length (DEFAULT_MAX_PROFILE_LENGTH) |

### Validation Rules

| Rule             | Description                                          |
|------------------|------------------------------------------------------|
| Maximum length   | 64 characters (configurable via `max_length`)        |
| Character set    | ASCII alphanumeric, hyphens (`-`), underscores (`_`) |
| Start character  | Must start with alphanumeric character               |
| Empty string     | Rejected                                             |
| Windows reserved | CON, PRN, AUX, NUL, COM1-9, LPT1-9 rejected          |
| Path traversal   | `/`, `\`, `..` rejected                              |
| Control chars    | Rejected                                             |

### Error Handling

Raises `ValueError` with descriptive message on invalid input.

---

## Configuration Overrides

`adapters/config/overrides.py` parses and applies `--set SECTION.KEY=VALUE`. Public names
(`__all__`):

| Name              | Kind     | Purpose                                                                                 |
|-------------------|----------|-----------------------------------------------------------------------------------------|
| `parse_override`  | function | Split one `SECTION.KEY[.SUBKEY...]=VALUE` string into a `ConfigOverride`                |
| `coerce_value`    | function | Read a raw value as JSON (bool, number, null, array, object), falling back to the text  |
| `nest_overrides`  | function | Parse all `--set` values into the nested mapping they override, refusing contradictions |
| `apply_overrides` | function | Deep-merge the overrides into a `Config`, recording their provenance as `CLI_LAYER`     |
| `ConfigOverride`  | class    | One parsed override: section, key path and value                                        |
| `CoercedValue`    | type     | Union of the types `coerce_value` can return                                            |
| `CLI_LAYER`       | constant | Provenance layer name (`"cli"`) for a value that came from `--set`                      |

---

## Testing Infrastructure

### In-Memory Adapters

The `adapters/memory/` package provides lightweight implementations for testing:

| Module              | Protocols Satisfied                                                         |
|---------------------|-----------------------------------------------------------------------------|
| `memory/config.py`  | `GetConfig`, `GetDefaultConfigPath`, `DeployConfiguration`, `DisplayConfig` |
| `memory/logging.py` | `InitLogging`, `CheckLoggingConfig`                                         |

`composition.build_testing()` wires these in-memory adapters for configuration and logging, and
the same real filesystem and SQLite adapters as `build_production()` for `snap`, `diff`, `show`
and `export`: they need no external resource, and tests run them on `tmp_path`.

### Test Fixtures (conftest.py)

`system_layers_in_tmp_path` and `user_layer_in_tmp_path` live in the rootdir `conftest.py`; the rest in
`tests/conftest.py`.

| Fixture                     | Purpose                                                                                                                                                                                                                                                   |
|-----------------------------|-----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| `config_factory`            | Creates real `Config` instances from test data                                                                                                                                                                                                            |
| `inject_config`             | Injects config into CLI path                                                                                                                                                                                                                              |
| `cli_runner`                | Fresh `CliRunner` per test                                                                                                                                                                                                                                |
| `strip_ansi`                | Strips ANSI escape codes from output                                                                                                                                                                                                                      |
| `clear_config_cache`        | Clears LRU cache before tests                                                                                                                                                                                                                             |
| `managed_traceback_state`   | Resets/restores traceback configuration                                                                                                                                                                                                                   |
| `isolated_logging_state`    | Autouse: after every test, shuts the lib_log_rich runtime down and restores the root logger; yields that restore step                                                                                                                                     |
| `system_layers_in_tmp_path` | Autouse: points the app and host layers (`LIB_LAYERED_CONFIG_ETC`, `_MAC_APP_ROOT`, `_PROGRAMDATA`) at an empty directory under `tmp_path` and returns it                                                                                                 |
| `user_layer_in_tmp_path`    | Autouse: points the user layer (`XDG_CONFIG_HOME`, `LIB_LAYERED_CONFIG_MAC_HOME_ROOT`, `_APPDATA`, `_LOCALAPPDATA`) at an empty directory under `tmp_path` and returns it, so a real deploy writes there; `HOME` is left alone because git and uv read it |
| `app_layer_config_file`     | The app layer's `config.toml` path under the redirect, its directory created                                                                                                                                                                              |
| `user_layer_config_file`    | The user layer's `config.toml` path under the redirect, its directory created                                                                                                                                                                             |

---

**Last Updated:** 2026-12-05 (snapshot modules, snap/diff/show/export, file format)
