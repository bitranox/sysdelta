# Module Reference: Architecture & File Index

## Status

Describes the modules as they are in the source tree. Update it with every change that adds,
moves or removes a module, a CLI option or a public name.

---

## Related Files

### Domain Layer
- `src/sysdelta/domain/behaviors.py`  -  Pure domain functions (greeting)
- `src/sysdelta/domain/enums.py`  -  Type-safe enums (OutputFormat, DeployTarget) and the snapshot vocabulary (EntryKind, HashAlgorithm, HashState, SourceKind, Capability, ExeType, DiffCategory, IncludeGroup, ExportFormat, StoreKind, RegistryEntryKind, NoticeCode, SubjectKind, ChangeEffect, Explained)
- `src/sysdelta/domain/errors.py`  -  Domain exceptions: ConfigurationError, and the SysdeltaError family (OutputExistsError, StoreFormatError, SchemaVersionError, StoreAccessError, RootMismatchError, DuplicateRootLabelError, RegistrySourceError, LogFormatError)
- `src/sysdelta/domain/records.py`  -  Immutable snapshot records: FileRecord (one entry), RootInfo, SnapshotOptions, SnapshotMeta
- `src/sysdelta/domain/paths.py`  -  String-only path rules: match keys, absolute keys, root labels, display paths, sizes, `LABEL=PATH` arguments, `safe_text` and `printable`
- `src/sysdelta/domain/pairing.py`  -  Which entry of one snapshot is which entry of the other: same name first, then a rename that changed only case
- `src/sysdelta/domain/exetype.py`  -  Executable type (PE, ELF, Mach-O, script) from the first bytes of a file
- `src/sysdelta/domain/volatile.py`  -  Volatile-path rule and the default exclude patterns
- `src/sysdelta/domain/acl.py`  -  Readable text of a Linux POSIX ACL extended attribute value
- `src/sysdelta/domain/registry.py`  -  Registry keys and values: their records, paths and names (`safe_name` escapes what text cannot hold), match keys, readable data and the classification of one pair
- `src/sysdelta/domain/own_traces.py`  -  The registry values Windows writes because sysdelta ran: the last run
  time (BAM) of a program either snapshot names in `self_programs`. `diff` gives such a value the category
  `self` when both snapshots read the running registry of one host and the value is new or `modified`
- `src/sysdelta/domain/registry_changes.py`  -  Pairs the ordered keys and values of one hive in two snapshots
- `src/sysdelta/domain/procmon.py`  -  Process Monitor events and processes (LogEvent, EventDetail, LogProcess, ProcessSeen), the names of the operations, what each event changes (`effects_of`), and whether what was done explains a change (`Verdict`)
- `src/sysdelta/domain/procmon_paths.py`  -  The key under which a path of a Process Monitor log and a change of a diff (ChangeRow) meet, and the rules for such keys
- `src/sysdelta/domain/classify.py`  -  Diff classification of one entry pair, the self rule and the summary counts

### Application Layer
- `src/sysdelta/application/ports.py`  -  Callable Protocol definitions for adapter functions, `LogSource`, an open Process Monitor log, `OpenLogs`, which opens several, and `Trace`, which tells who did what to a change
- `src/sysdelta/application/models.py`  -  Requests, results, plans, the walked entry (`WalkedEntry`: path, record and device) and the pinned column lists (`SNAPSHOT_COLUMNS`, `DIFF_COLUMNS`) of the stores
- `src/sysdelta/application/snapshot.py`  -  The `take_snapshot` use case: describe the roots, walk them, read content on a thread pool, write in bounded batches
- `src/sysdelta/application/registry.py`  -  The registry part of `take_snapshot`: batches bounded by rows and by bytes, and the count of keys that could not be read
- `src/sysdelta/application/procmon.py`  -  The `explain_changes` use case: takes the events of Process Monitor logs into a `Trace`, judges every change of a diff by what it holds, and writes both; the warnings about logs that do not fit the diff
- `src/sysdelta/application/leftovers.py`  -  `search_leftovers`, `leftover_notice`: the warning of `snap` and `procmon` about partial files that other runs left beside the output
- `src/sysdelta/application/sightings.py`  -  `RootSightings`, `unseen_notice`: which roots of the diff no event of the logs lies in, and the warning about those with changes
- `src/sysdelta/application/tally.py`  -  `PathTally`: counts the paths a warning reports and keeps the first three

### Adapters Layer
- `src/sysdelta/adapters/config/loader.py`  -  Configuration loading with LRU caching
- `src/sysdelta/adapters/config/deploy.py`  -  Configuration deployment
- `src/sysdelta/adapters/config/display.py`  -  Configuration display (TOML/JSON output, redaction)
- `src/sysdelta/adapters/config/overrides.py`  -  CLI `--set` override parsing and deep-merge
- `src/sysdelta/adapters/config/settings.py`  -  The `[snapshot]`, `[registry]` and `[diff]` engine settings, validated strictly (`ConfigurationError` with one `<section>.<key>: <reason>` line per problem)
- `src/sysdelta/adapters/fs/`  -  Filesystem adapters:
  - `__init__.py`  -  Package marker
  - `mountinfo.py`  -  The Linux mount table: one parser of `/proc/self/mountinfo` lines (mount point, filesystem type, device) that the root description and the walker share
  - `roots.py`  -  `absolute_path`, root description (case sensitivity, filesystem type, capabilities), the system roots and the host facts
  - `walker.py`  -  The scandir walker: one `WalkedEntry` (its `FileRecord` and device) per entry, `.gitignore`-style excludes through igittigitt, never following a symlink or junction below a root, and listing a directory only while its path still names the directory it recorded (`DirectoryChangedError` otherwise)
  - `content.py`  -  The content reader: hash, executable type and kept text of one regular file, read once in chunks, stored only when the open file is the walked entry (same device and inode, `FileReplacedError` otherwise) and its size and mtime match the walk before and after the read (`FileChangedError` otherwise); its text holds at most the walked size, and `ContentReader` gives a read up after the chunk in progress once the run stops (`ReadStoppedError`)
- `src/sysdelta/adapters/procmon/`  -  Readers of Process Monitor logs:
  - `__init__.py`  -  Package marker
  - `csv_log.py`  -  `open_csv`: a log saved as CSV as a `LogSource`, read one row at a time; the length of a row and the number of processes are bounded
  - `log_file.py`  -  `LogFile`: a regular file opened for reading, with the refusals the readers share
  - `logs.py`  -  `open_logs`: the logs of one recording, told apart by their content, put in order and closed together
  - `pml.py`  -  `open_pml`: a PML log as a `LogSource`, read one event at a time; every offset, size and count from the file is checked before it is used
  - `pml_layout.py`  -  The layout of a PML: its numbers and texts, the limits, and the decoding of one event
- `src/sysdelta/adapters/registry/`  -  Registry adapters, on top of lib_registry:
  - `__init__.py`  -  Package marker
  - `reading.py`  -  `open_registry`: the hives a request names, one root each, and the warnings about them
  - `walk.py`  -  The walk over one hive, depth first, holding only the open keys from its root down to the current one
  - `windows_folder.py`  -  The hive files of a Windows folder and of its users; follows no link
  - `protected.py`  -  Saves SAM and SECURITY into a private temp folder and deletes it
- `src/sysdelta/adapters/store/`  -  SQLite stores:
  - `__init__.py`  -  Package marker
  - `connection.py`  -  The only place that opens SQLite: connection helpers, the URI a store is opened through (`sqlite_file_uri`: a UNC path gets an empty authority), error mapping (`store_error`), rows fetched one at a time, so a row generator closed after its connection raises nothing (`fetched_rows`), output preparation (`prepare_output`, returning the checked `PreparedOutput` the placement takes), the 0600 file mode, the partial-file lifecycle every writer shares (`write_via_partial`, `create_store`, `put_in_place` with its no-replace placement without `--force`, `discard_partial`) and the output-is-an-input refusal (`refuse_output_among`)
  - `snapshot.py`  -  The `.sdsnap` writer (`create_snapshot`) and reader (`open_snapshot`)
  - `private_file.py`  -  Creates a file, and checks and closes an open folder, on Windows so that only its user, administrators and the system can open it
  - `registry_tables.py`  -  The registry tables of a snapshot: schema, writer and reader
  - `registry_cells.py`  -  What the listed columns hold for a registry key or value
  - `diff.py`  -  `diff_snapshots`: pairs two snapshots by root label and their entries by name (`domain/pairing.py`) and writes the `.sddiff` store
  - `change_cells.py`  -  The checked reading of the cells of a stored change, for the readers of a `.sddiff`
  - `changes.py`  -  `open_changes`: a `.sddiff` as the match with a log needs it: its time, its computers, its roots and its changes one at a time
  - `trace.py`  -  `TraceStore`: the working store that follows files, keys and values through the renames, links and deletions of a Process Monitor log and tells who did what to a change; a file on disk that is deleted afterwards
  - `procmon.py`  -  `write_procmon`: the `.sdproc` store, each change with the programs behind it; `open_trace`: the working store beside it, deleted when the block ends
  - `change_rows.py`  -  What the views of a list of changes share: which rows a `RowQuery` keeps (`ChangeFilter`, `PathMatcher`) and the open file behind them (`ChangeView`)
  - `procmon_view.py`  -  `open_result`: the rows of a `.sdproc` file, one per change and cause, with the numbers of both, and the totals per program
  - `scratch.py`  -  `scratch_output`: the path of a private result in the user's cache folder, deleted when the block ends; removes what killed runs left there more than a day ago
  - `view.py`  -  `open_store`: rows of a snapshot, a diff or a result of `procmon` as mappings of the pinned columns, filtered by a `RowQuery`; `open_procmon_result`: a result of `procmon` only, as `ProcmonView`
  - `export.py`  -  `export_store`: every row of a store to CSV or JSON Lines
- `src/sysdelta/adapters/logging/setup.py`  -  lib_log_rich initialization; takes only the `LOG_*` lines of a `.env`, and raises `InvalidLoggingConfigError` for a refused `[lib_log_rich]` value or `LOG_*` variable, after starting logging with lib_log_rich's own defaults at the bundled console level (`BUNDLED_CONSOLE_LEVEL`, WARNING, pinned to `90-logging.toml` by a test; and without the `LOG_*` variables only when one of them is refused); `check_logging_config` refuses another configuration's logging settings through lib_log_rich's `validate_config`, without touching the running runtime; `run_logdemo` runs lib_log_rich's demo and raises `InvalidLoggingConfigError` for a `LOG_*` variable the demo refuses
- `src/sysdelta/adapters/cli/`  -  CLI adapter package:
  - `__init__.py`  -  Public facade
  - `constants.py`  -  Shared constants
  - `safe_console.py`  -  Encode-safe terminal output; use `safe_console.echo` instead of `click.echo`
  - `exit_codes.py`  -  POSIX exit codes (ExitCode IntEnum)
  - `context.py`  -  Click context helpers (`CLIContext`) and the traceback preference state
  - `config_load.py`  -  Configuration load for the CLI; records a load failure, `require_config` refuses with exit 78, `check_logging` checks the logging settings of a configuration reloaded by `config --profile`, refusing them as the root does
  - `root.py`  -  Root command group
  - `main.py`  -  Entry point
  - `input_path.py`  -  `input_path`: a file `diff` or `procmon` reads, made absolute; one that is not a file is a usage error
  - `change_text.py`  -  How `show` and `procmon` write a change and what a program did to it, every text safe for a terminal
  - `clean_stop.py`  -  `clean_stop`: turns SIGTERM, SIGHUP and Ctrl-Break into an exception while `procmon` works, so that its private file is deleted
  - `procmon_report.py`  -  The human report of `procmon`, written while the result is read, and the counts it shares with `--json`
  - `output_path.py`  -  `output_path`: the `-o/--output` value of `snap`, `diff`, `export` and `procmon` made absolute; an empty value is a usage error
  - `running_programs.py`  -  The real paths of the Python programs this process consists of (Windows only)
  - `registry_options.py`  -  The registry options of `snap`, checked and turned into a `RegistryRequest`
  - `typed_click.py`  -  Strictly typed wrappers for rich_click's `option`, `argument`, `version_option` and `get_current_context`
  - `envelope.py`  -  The `--json` envelope and the `Warning:`/`Error:` lines the snapshot commands share; `emit_rows` streams a row listing; `display_text` (`safe_text`, then `printable`) is how every command shows a path or message
  - `commands/snap.py`  -  snap command
  - `commands/diff.py`  -  diff command (and the `--include` choices `show` shares)
  - `commands/show.py`  -  show command
  - `commands/export.py`  -  export command
  - `commands/procmon.py`  -  procmon command
  - `commands/info.py`  -  info, hello, fail commands
  - `commands/config.py`  -  config, config-deploy, config-generate-examples commands
  - `commands/logging.py`  -  logdemo command

### Adapters Layer (In-Memory / Testing)
- `src/sysdelta/adapters/memory/__init__.py`  -  Public facade + Protocol conformance assertions
- `src/sysdelta/adapters/memory/config.py`  -  In-memory config adapters
- `src/sysdelta/adapters/memory/scratch.py`  -  The private result of `procmon` in a temporary folder, away from the user's cache folder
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
- `src/sysdelta/adapters/config/defaultconfig.d/90-logging.toml`  -  Logging defaults (console level WARNING)

### Tests
- `conftest.py` (repository root)  -  The two configuration-layer redirects; at the root so they also reach the doctests `--doctest-modules` collects from `src/`
- `tests/conftest.py`  -  Shared fixtures (see Test Fixtures below)
- `tests/layer_roots.py`  -  The environment variables that place each configuration layer, shared by both conftests and the subprocess tests
- `tests/isolated_cli.py`  -  Runs the real CLI in a subprocess without the developer's configuration or `LOG_*` variables
- `tests/fs_walk_helpers.py`  -  Helpers of the walker tests: describe a `tmp_path` root and walk it
- `tests/hive_builder.py`  -  Writes small registry hive files byte by byte
- `tests/pml_writer.py`  -  Writes small Process Monitor logs, as PML and as CSV, from one description of the events
- `tests/procmon_bench.py`  -  Matches made-up logs with a made-up diff and reads the result back in a few words per change
- `tests/procmon_that_waits.py`  -  Runs the real `procmon` and waits in it, for a test to stop it
- `tests/procmon_ready_result.py`  -  Runs the real `procmon` on a result that is written already, to measure the report alone
- `tests/procmon_result.py`  -  Writes a `.sdproc` file with exactly the rows a test names
- `tests/registry_factory.py`  -  Builds snapshots with registry roots through the production writer
- `tests/snapshot_fakes.py`  -  Fakes behind the ports of `take_snapshot` that record what it does with them
- `tests/snapshot_factory.py`  -  Builds `.sdsnap` files with exactly the records a test states, through the production writer
- `tests/trace_log.py`  -  Records the events of a made-up log in a trace and reads back who did what, in a few words
- `tests/trace_model.py`  -  Files followed by identity in plain Python, to compare a trace with on random logs
- `tests/rss_probe.py`  -  Measures the peak resident memory of one command in a child process
- `tests/toml_files.py`  -  Reads a TOML file in the tests, on every interpreter the CI matrix runs
- `tests/test_application_models.py`  -  Checks the application data classes make on the values they are built with
- `tests/test_behaviors.py`  -  Domain function tests
- `tests/test_cache_effectiveness.py`  -  Configuration loading returns consistent (cached) results
- `tests/test_cli_config.py`  -  `config`, `config-deploy`, `config-generate-examples` commands
- `tests/test_cli_config_errors.py`  -  A configuration that cannot be loaded: who reports it, and who still runs
- `tests/test_cli_console_level.py`  -  At the bundled console level `snap`, `diff`, `show` and `export` write only `Warning:` and `Error:` lines on stderr; INFO brings their log lines back; a refused logging setting keeps the bundled level
- `tests/test_cli_core.py`  -  Traceback, main entry, help, hello, fail, info, unknown command
- `tests/test_cli_diff.py`  -  `diff` through the real CLI on snapshots the real `snap` took
- `tests/test_cli_diff_own_files.py`  -  Which rows `diff` groups as `self`: the outputs, their folders and leftovers, and the user's files with a similar name
- `tests/test_cli_docstring_examples.py`  -  Runs the doctest in every command callback's docstring
- `tests/test_cli_env_file.py`  -  `--env-file` path passing, validation and value override
- `tests/test_cli_exit_codes.py`  -  Exit codes through the CLI
- `tests/test_cli_export.py`  -  `export` through the real CLI
- `tests/test_cli_main_exit.py`  -  Exit codes and stderr through the real `main()` entry point
- `tests/test_cli_overrides.py`  -  `--set` through the CLI
- `tests/test_cli_procmon.py`  -  `procmon` through the real CLI: the report, the JSON document, the result file, what is left behind, hostile texts, the exit codes
- `tests/test_cli_procmon_stopped.py`  -  A real `procmon` process told to stop leaves no private file
- `tests/test_cli_show.py`  -  `show` through the real CLI
- `tests/test_cli_snap.py`  -  `snap` through the real CLI with the real filesystem and store adapters
- `tests/test_cli_snap_registry.py`  -  The registry options of `snap` through the real CLI, on built hive files
- `tests/test_cli_snapshot_integrity.py`  -  A damaged `.sdsnap` (an entry of a root with no `roots` row, a malformed entry row) is one `StoreFormatError` in `show`, `export` and `diff`
- `tests/test_cli_undecodable_paths.py`  -  A path holding an undecodable byte is shown in its stored (`safe_text`) form in the human lines and the `--json` envelope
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
- `tests/test_domain_registry.py`  -  Registry names, paths, readable data and the classification of one pair
- `tests/test_domain_registry_changes.py`  -  Pairing the registry rows of two snapshots
- `tests/test_domain_verdict.py`  -  Which effect explains which change, one case per pair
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
- `tests/test_memory_bounds.py`  -  Peak memory of snap, diff, show and export does not grow with the size of the tree, and that of `procmon` not with the events of a log or the programs of a change
- `tests/test_memory_logging.py`  -  Testing-composition logging runtime and the per-test logging reset
- `tests/test_metadata.py`  -  Package metadata and PEP 561 marker tests
- `tests/test_metadata_sync.py`  -  `__init__conf__` constants stay in sync with `pyproject.toml`
- `tests/test_module_entry.py`  -  `python -m` entry tests
- `tests/test_packaging.py`  -  The source distribution carries the package, its tests and its docs, and nothing else
- `tests/test_permission_defaults.py`  -  `config-deploy` hands permissions to lib_layered_config: `--set` overrides, `.env` and deployed destinations never decide a mode, refusals exit 78
- `tests/test_platform_markers.py`  -  The `os_*` markers skip a test off its platform
- `tests/test_ports.py`  -  Protocol conformance tests
- `tests/test_private_file.py`  -  Who may read the files sysdelta writes on Windows
- `tests/test_property_overrides.py`  -  Property-based `--set` override tests
- `tests/test_quickstart_notebook.py`  -  The Quickstart notebook installs a checkout whatever its path looks like
- `tests/test_registry_reading.py`  -  Which hives a snapshot reads, under which names, and what it warns about
- `tests/test_registry_rows.py`  -  Registry keys and values in `diff`, `show` and `export`
- `tests/test_registry_walk.py`  -  The registry walk over built hive files
- `tests/test_procmon_use_case.py`  -  Who made each change: the rules, the user behind HKCU, the time between the snapshots, the counts, the warnings and the runs that fail
- `tests/test_reset_git_history.py`  -  `reset_git_history.sh` publishes the whole project tree, untracked files included
- `tests/test_safe_console.py`  -  Legacy-codepage output tests, plus the guard forbidding direct `click.echo`
- `tests/test_settings.py`  -  The `[snapshot]`, `[registry]` and `[diff]` engine settings
- `tests/test_settings_dotenv_numbers.py`  -  Digit-only `.env` values reach every text setting as the text the operator wrote
- `tests/test_snapshot_registry.py`  -  The registry part of `take_snapshot`: its order, warnings and batches
- `tests/test_snapshot_use_case.py`  -  The `take_snapshot` use case, driven through its ports with small fakes
- `tests/test_spec_test_names.py`  -  Every test the P1 plan names exists, or its replacement is named in "Departures from the P1 plan"
- `tests/test_store_diff.py`  -  The `.sddiff` store: pinned schema and the diff rules, on snapshots built with exact records
- `tests/test_store_procmon.py`  -  The `.sdproc` store: pinned schema, who may read it, damaged diffs, and the memory of a long log
- `tests/windows_account.py`  -  Folders of other owners, junctions, and this user without elevation, for tests on Windows
- `tests/scratch_env.py`  -  The environment and the place of a cache folder of a test's own
- `tests/test_store_scratch.py`  -  The private file of `procmon`: where it lies, who may read it, that it is deleted, and which leftovers are
- `tests/test_store_procmon_view.py`  -  The view of a `.sdproc` file: its columns, each filter, damaged files, and the memory of a large result
- `tests/test_store_registry.py`  -  The registry tables of a snapshot store
- `tests/test_store_snapshot.py`  -  The `.sdsnap` store: pinned schema, writer, reader and the output refusals
- `tests/test_store_trace.py`  -  The working store of Process Monitor events: every rule on small made-up logs, random logs against a model, the query plans and the memory of a long log
- `tests/test_store_view.py`  -  The store view: rows of a `.sdsnap` or `.sddiff` file as pinned mappings, filtered as asked
- `tests/test_windows_build.py`  -  The settings and the icon of the Windows program

---

## Architecture

### Layer Assignments

| Directory/Module    | Layer       | Responsibility                                                     |
|---------------------|-------------|--------------------------------------------------------------------|
| `domain/`           | Domain      | Pure logic  -  no I/O, logging, or frameworks                      |
| `application/`      | Application | Protocol definitions, data models and the `take_snapshot` use case |
| `adapters/config/`  | Adapters    | Configuration loading, deployment, display, engine settings        |
| `adapters/logging/` | Adapters    | lib_log_rich initialization                                        |
| `adapters/fs/`      | Adapters    | Root description, directory walk, file content (hash, type, text)  |
| `adapters/procmon/` | Adapters    | Process Monitor logs, read one event at a time                     |
| `adapters/store/`   | Adapters    | SQLite snapshot, diff and result stores, the store view, exports   |
| `adapters/cli/`     | Adapters    | Click CLI framework integration                                    |
| `adapters/memory/`  | Adapters    | In-memory implementations for testing                              |
| `composition/`      | Composition | Wires adapters to ports                                            |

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
| 129  | `SIGNAL_HUP`        | Hangup (SIGHUP): the terminal was closed or the connection to it was lost                                |
| 130  | `SIGNAL_INT`        | Interrupted (SIGINT/Ctrl+C)                                                                              |
| 141  | `BROKEN_PIPE`       | Output pipe closed                                                                                       |
| 143  | `SIGNAL_TERM`       | Terminated (SIGTERM)                                                                                     |

`procmon` ends with 0 (reported, changes without an explanation included), 1 (a file that cannot be
read or written, a refused log) or 2 (a usage error, PML and CSV logs in one call, a log given
twice, a `--user` the diff does not hold). While it reads the logs and writes the report it takes
SIGTERM (exit code 143), SIGHUP (129) and on Windows Ctrl-Break (149, which has no name in the table),
deletes its unfinished and private files and then ends (`clean_stop.py`). Started with SIGHUP ignored,
as `nohup` does, it goes on after a hangup. SIGKILL and Windows' TerminateProcess end it with the files
left behind. No other command handles these signals, so the partial file of a `snap`, `diff` or `export`
stopped that way stays.

The snapshot commands `snap`, `diff`, `show` and `export` use four of these:

| Code | Meaning for `snap`, `diff`, `show`, `export`                                                                                                                                                              |
|------|-----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| 0    | The file was written (`snap`, `diff`, `export`) or listed (`show`)                                                                                                                                        |
| 1    | An operational failure: a refused or existing output, a file that is not a sysdelta store, a store that cannot be created or read, an I/O error                                                           |
| 2    | A usage error: unknown option, bad value, missing or conflicting options, a missing input file, a `--path` that is empty or not a directory, an empty `-o`, a diff-only option given to `show` a snapshot |
| 78   | An invalid `[snapshot]` or `[diff]` configuration value, or a configuration that did not load (`snap` and `diff` only; `show` and `export` read no configuration)                                         |

Entries `snap` could not read do not change its exit code: each is stored with the exception's
class name in its `error` column, counted per root, and reported by one `entry_errors` warning.
A directory whose listing fails part way keeps the entries read before the failure, and its own
row carries the error.

No command ends with 130 or 141 today, although the table names them for an interrupt and a
closed output pipe; both cases are open questions waiting for a fix in the CLI template or
`lib_cli_exit_tools` (see "Open questions (not decided)" below):

- Ctrl+C (SIGINT) ends a command with exit code 1, and stderr holds an empty line and
  `Abort: ` (click turns the interrupt into its `Abort` error before the exit-code mapping of
  `lib_cli_exit_tools` sees it). The partial output file is removed, also when the interrupt
  arrives during the final rename. A file a worker thread is reading when Ctrl+C arrives is
  given up after the chunk in progress (`read_chunk_bytes`), so the interrupt takes effect
  after at most one more chunk per worker, whatever the size of the file.
- A command whose stdout reader goes away before all output was written ends with exit code
  120: `sysdelta show FILE | head -1` prints `Error: [Errno 32] Broken pipe` and "Exception
  ignored while flushing sys.stdout", and a command whose whole output fits in the stream buffer
  (`sysdelta info` with its stdout already closed) prints only the second message. A failure
  such as `OutputExistsError` keeps its own exit code 1 when its stdout reader is gone too.

### The `--json` envelope

With `--json`, `snap`, `diff`, `procmon`, `show` and `export` write one JSON document followed by a newline
to stdout, and nothing else:

```json
{"ok": true, "command": "diff", "data": {...}, "warnings": [{"code": "unpaired_root", "message": "..."}]}
{"ok": false, "command": "diff", "error": {"type": "OutputExistsError", "message": "..."}, "warnings": []}
```

`error.type` is the exception's class name. Warning codes are `output_inside_root`,
`leftover_partials`, `signatures_unavailable`, `mounts_skipped`, `entry_errors` (from `snap`, in that order), `options_differ`,
`unpaired_root`, `entry_errors` (from `diff`, in that order: one `options_differ` per option that changes the
entry set and differs between the snapshots, `one_file_system` before `excludes`, then one per hash setting that
keeps files from a content compare, `hash_algorithm` before `max_hash_size`, then one `unpaired_root` per
root label present in one snapshot only, in ascending label order, then one `entry_errors` per snapshot that
recorded entries it could not read, the old one before the new one), and `log_other_host`, `log_no_overlap` or
`log_no_events`, `log_without_dates`, `log_damaged_events`, `log_unknown_operations`, `log_no_windows_root`,
`log_user_unknown`, `log_root_unseen` and last `leftover_partials` (from `procmon`, in that order). Without
`--json`, each warning is one `Warning: <message>` line on stderr and a failure is one
`Error: <message>` line on stderr; at the bundled console log level (WARNING) nothing else
reaches stderr, except after Ctrl+C or a stdout reader that went away (see "Exit Codes").
Every path these commands print, in the envelope and in the human lines (an `output`, a root
label, a warning or an error message), is in the stored (`safe_text`) form, the form `show`
gives: an undecodable byte of a POSIX name reads as the six characters of its escape
(`\udcff`; in `--json` text `\\udcff`). A usage error (exit 2) and a configuration error (exit 78)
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

### Output files of snap, diff, procmon and export

`snap`, `diff`, `procmon` (with `-o`) and `export` make every path they receive absolute (`os.path.abspath`, no symlink
followed), write to a partial file of their own, `<output>.<random hex>.partial`, created
exclusively in the output's directory, and rename it onto the output only when complete; on a
failure before the content is complete (Ctrl+C included) only that partial file is removed and
an earlier output stays as it was. When only the final rename fails or is refused, the complete
partial file is kept and the error names its path (in the `safe_text` form), so the finished
work can be renamed onto the output by hand; the exit code is the one the error has anyway
(1). The kept file is a partial file like a crashed run's: nothing removes it, and the next
run that writes that output (`snap` or `procmon`) names it in its `leftover_partials` warning. Two runs on one
output each write their own partial file. With `--force` the last rename wins, and a rename
that fails (on Windows, an old output open in another program; a directory that appeared at
the output) ends with `StoreAccessError`. Without `--force` the
rename never replaces a file that appeared at the output during the run (another run's, another
program's): it is refused with `OutputExistsError` (exit 1), that file stays as it was and the
finished partial file is kept and named, so of two runs the first to finish keeps the output. The refusal is
part of the placement itself: on Windows the move does not replace an existing name, on POSIX
the file gets the output name by `link`, which refuses a taken name, and then loses its partial
name. On a file system without hard links (FAT, exFAT, many SMB shares) `link` fails; there the
output name is checked and then renamed onto, and a file created between the check and the
rename, a window of a few system calls, is still replaced. A partial file left by a
crashed run is never removed by another run: it cannot be told from the partial file of a run
that is writing the same output right now. Every name of the form `<output>.<16 lowercase
hex>.partial` in the output's directory is such a file (`domain.paths.partial_owner`), and it
is sysdelta's own: `diff` reports one as `self`, and `snap` and `procmon -o` name the ones beside
their output in a `leftover_partials` warning. A result of `procmon` does not keep that warning, which is about the
folder and not about the result. `snap` still records one inside a scanned root as a normal row,
unless it is the run's own current partial file. Only a regular file can be a partial file
(for `diff`, also the error row of one that vanished while it was walked): a directory, a
symbolic link, a FIFO, a socket or a device with such a name is none, and neither is a `diff`
row whose kind changed between the snapshots. The written file is
mode 0600 on POSIX; on Windows only its user, administrators and the system have rights on it, whatever
its folder allows (`private_file.py`; FAT and exFAT keep no rights). A store on a UNC path (`\\server\share\...`, an administrative share such as
`\\localhost\C$\...` included), written or read, is opened through `file:////server/share/...`:
`Path.as_uri()` puts the server in the URI authority, which SQLite refuses (and drops when it is
`localhost`), while an empty authority hands the Windows build the path `//server/share/...`,
which it opens as the UNC path. `snap` never records its own output or its own current partial file: the walker
leaves out an entry with the same name as one of them (case-folded on a case-insensitive root) in the same directory,
the directory compared by device and inode, so an output spelled through a symlink into a root is
left out too. These names are compared in
Unicode composed form (`domain.paths.own_name_key`), so an output a filesystem lists
decomposed (as HFS+ does) is still the tool's own; every other name is compared as the
operating system returns it. An entry whose name equals the given one only after that folding
is left out only when it is the same file as the skip path (device and inode, links not
followed, both read when the entry is met): on a filesystem that compares case or Unicode form
it is a user's file, and it is recorded, a directory with everything below it. Such a walk also
reports the output's exact name in the root, which `snap` stores in `own_entries` (see "Store
schemas") and a later `diff` decides `self` by, and how it spells the output (the root's path joined
with the directories below it), which `snap` adds to `self_paths` when it differs from the output's
own text. Before writing, the output is refused (exit 1):

- when it is a directory, or exists and is not a regular file (a FIFO, a device node, a socket),
  with or without `--force`;
- when it exists, a symbolic link whose target is missing included, and `--force` is not given
  (`OutputExistsError`);
- for `diff`, `procmon` and `export`, when it is one of the command's own input stores, with or without
  `--force`.

### snap

Take a snapshot of directory trees (`--path`) or of the whole system (`--system`), of a registry
(`--registry`, `--hive` or `--windows-root`), or of files and a registry together, into one
`.sdsnap` file. Every file entry gets its metadata; a regular file also gets a content hash, its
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
| `--registry`                          | Snapshot the registry of the running Windows                                               |
| `--protected-hives`                   | With `--registry`, as administrator: include all of SAM and SECURITY                       |
| `--hive NAME=FILE`                    | A registry hive file and the name it gets; repeatable                                      |
| `--windows-root DIRECTORY`            | The registry of a Windows that is not running: the directory that holds its Windows folder |
| `--hash [sha256\|xxh3\|blake3\|none]` | The content hash; `none` records no hash (default: `sha256`)                               |
| `--max-hash-size SIZE`                | Do not hash files larger than SIZE (e.g. `100M`)                                           |
| `--keep-text-under SIZE`              | Keep the text of UTF-8 files smaller than SIZE, hashed or not, at most `16M`               |
| `--exclude PATTERN`                   | A `.gitignore`-style rule for files; repeatable                                            |
| `--one-file-system`                   | Stay on the device of each root                                                            |
| `--ignore-case / --no-ignore-case`    | Treat names as case-insensitive or sensitive; default: the platform's rule                 |
| `--signatures`                        | Record signature status (not available yet: a warning, and the field stays not comparable) |
| `--force`                             | Replace an existing snapshot file                                                          |
| `--json`                              | Print one JSON document instead of text                                                    |

At least one source is required. `--path` and `--system` exclude each other, and so do
`--registry`, `--hive` and `--windows-root`. The options from `--hash` to `--signatures` concern
files only. A SIZE is ASCII digits with an optional
ASCII `K`, `M` or `G` suffix in either case (powers of 1024); anything else, U+212A KELVIN SIGN
included, is a usage error naming the option. A root's label is the text before the first `=` when it matches
`[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}`, else the root's absolute path (with `/` separators,
case-folded on a case-insensitive root); two roots with one label are a
usage error. `diff` pairs roots by label, so give a root the same label in both snapshots.
The platform's case rule is case-insensitive on Windows and macOS, case-sensitive elsewhere.

`--system` covers `/` on POSIX (with `--one-file-system` implied) and the root of every fixed
drive on Windows. Every root skips `/pagefile.sys`, `/hiberfil.sys`, `/swapfile.sys` and
`/swapfile`; a root at `/` also skips `/proc/`, `/sys/`, `/dev/` and `/run/`. Exclude rules are
case-folded on a case-insensitive root and compare case on a case-sensitive one, on every OS: the
root's case rule decides, never the platform's default of igittigitt, which the walker overrides.

Content is read by `[snapshot] hash_workers` threads, with at most twice that many files read
ahead, and fewer when the files read ahead could keep more than 64 MiB of text together (only
a regular file walked without an error can keep text; any other entry is passed through unread
and counts 0, `FileRecord.has_content_to_read`); on
Linux a file is opened with
`O_NOATIME` where the kernel allows it, so reading it does not change its access time. A file
is hashed only while it is the entry the walk recorded: the open file must have the recorded
device and inode (else the error `FileReplacedError`) and the recorded size and mtime, at the open and
after the read (else `FileChangedError`); such a row holds no hash and no text. Entries
are written in batches of `[snapshot] batch_rows`, and a batch is also written once its kept
text reaches 64 MiB, whichever comes first.

**Registry.** Each hive is a root of its own, so a snapshot of a running Windows and one of the
same disk mounted elsewhere compare with each other: `HKLM\SOFTWARE`, `HKLM\SYSTEM`, ...,
`HKU\.DEFAULT` and, per user, `HKU\<SID>` and `HKU\<SID>_Classes`. A key that only links to another
one (`HKLM\SYSTEM\CurrentControlSet`, `HKCU`, `HKCR`) is not followed. `--registry` also gives
`HKLM` itself as a root without its subkeys, and hives that exist only while Windows runs
(`HKLM\HARDWARE`). `--hive` splits its value at the first `=`.

The registry is read before the files, on one thread, and written in batches of `[snapshot]
batch_rows` that also end at 16 MiB. Value data above `[registry] keep_data_max_bytes` is stored
as its size and hash. `--protected-hives` saves SAM and SECURITY into a new private folder below
the system's temp folder, reads them there and deletes them before the first file is read; a run
that is killed can leave that folder behind. Without it the two hives are read as far as Windows
allows, which is one key each.

`--windows-root` looks for `Windows/System32/config` (without regard to case) and for
`NTUSER.DAT` and `UsrClass.dat` of the folders below `Users` and `Windows/ServiceProfiles`, and
takes a user's SID from the profile list of the SOFTWARE hive. It follows no link in that folder,
because a link of another machine can lead to a file of this one. A registry that cannot be read
at all (`--registry` off Windows, a `--hive` that is no hive, a `--windows-root` without Windows or
without one readable hive,
`--protected-hives` without administrator rights) is a usage error, and no file is created.

Registry warnings, before those about files: `hive_missing` (`--windows-root`: a hive is not
there or cannot be read), `hive_not_recovered` (the last write to the hive did not finish, for
example after a crash or in a copy of a running Windows' disk; its newest changes are in
transaction logs sysdelta does not read, and may be missing), `hive_damaged` (damaged records were
left out), `protected_hives` (the snapshot holds account password hashes), `registry_unread` (N
keys could not be read whole; the first three are named).

Warnings about files: `output_inside_root` (the output's real location, symlinks resolved, lies below the
real location of a scanned root, so writing it changes what is examined), `leftover_partials`
(N partial files of the output from other runs lie beside it, left by runs that stopped or
written by a run still in progress; the warning counts all of them, names the first three, and
sysdelta never deletes them; only a regular file is counted, so a directory, a symbolic link, a
FIFO, a socket or a device with such a name is not; a name that differs from the output's partial
name only in case, `OUT.sdsnap.<16 hex>.partial` beside `-o out.sdsnap`, is counted when the
output's spelling of it finds the same file (device and inode), as in a directory that ignores
case, so the output's directory needs no case rule of its own; or the output's directory could
not be searched for them, with the error's type),
`signatures_unavailable`, `mounts_skipped` (with `--one-file-system`, or `--system`
on POSIX: N directories lie on another filesystem; on Windows also, with or without those
options, N directories are reparse points such as a mounted volume or a junction; each is
recorded as a row but nothing below it is, and the warning names the first three),
`entry_errors` (N entries could not be read).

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
both sides and the same; when the file's own name differs, or a folder above it differs in case
and is not the same folder renamed, only while the file ids do not show another file), `metadata`,
`type_changed` or `self` (the tool's own output files,
their partial files `<output>.<16 lowercase hex>.partial` when every side of the row is a
regular file or the error row of one that vanished while it was walked, the times of their
parent directories, and the last run time Windows notes in the registry for the program running
sysdelta). Three groups are hidden
from the summary unless `--include` names them: `noise` (a metadata change of the access time
alone, or of a registry key's last write alone), `volatile` (cache and temp areas, such as `/tmp/` or `/var/cache/` below a filesystem
root, or a `.cache` directory anywhere) and `self`. The diff file holds every row whatever
`--include` says.

Two snapshots taken with a different `one_file_system` or different `excludes` (compared in
order) give one `options_differ` warning per such option, in that order, as
`domain.records.differing_entry_set_options` lists them (`domain.enums.EntrySetOption`). These
are the only options that change which entries a walk records. The `one_file_system` warning
names the side that did not descend into directories on another filesystem and says the entries
below such a directory are reported as `added` (the old side stayed) or `deleted` (the new side
stayed); the `excludes` warning says an entry one rule set leaves out and the other records is
reported as `added` or `deleted`.

After them, a different hash setting gives one `options_differ` warning, as
`domain.records.differing_hash_options` lists it (`domain.enums.HashOption`): a file is compared
by content only when both snapshots hashed it with the same algorithm, so a content change of a
file one side did not hash is missed, or shows only as `metadata` (or `modified`, by its size).
A different `hash_algorithm` (`--hash`, `none` on one side included) names both algorithms and
says content is not compared; a different `max_hash_size` names both limits (`<n> bytes`, or
`none` for no limit) and says a file one snapshot hashed and the other did not is not compared by
content. The `max_hash_size` warning is given only when both snapshots hash with the same
algorithm: under different algorithms the `hash_algorithm` warning already says no content is
compared, and with `--hash none` on both sides neither limit hashed a file. A different
`keep_text_under`, `signatures` or `system` gives no warning: the kept text is never compared,
signature status is not recorded yet (always not comparable), and `system` changes which roots a
run has, which the root labels show (`unpaired_root`). The diff itself is unchanged by any
warning.

A snapshot holding entries it could not read (a non-zero `errors` count on any of its roots,
the entries `snap` warned of with `entry_errors`) gives one `entry_errors` warning in `diff`,
naming the side and the count. A directory one snapshot could not list has no children in it, so
its entries are reported as `deleted` when the new snapshot could not list it and as `added`
when the old one could not, and the warning says which of the two applies to its side; the rows
themselves keep their category. An entry one snapshot listed but could not stat is stored
there as kind `other` with its error; beside the other snapshot's row it is `metadata` with
`changed` `["error"]`, not `type_changed`.

Registry keys and values of a hive are paired by name without regard to case, as Windows does. A
value whose data differs is `modified`, or `silent` when the last write of its key did not move;
one whose type alone differs is `type_changed`. A key whose last write alone differs is `metadata`
and `noise`, because every change of a value brings one. An entry a snapshot
lacks is unknown and not reported when the closest key around it that this snapshot holds was not read
whole; below a damaged key, one that was read whole shows what it holds, so its changes are reported. One `registry_unread` warning per snapshot counts those keys.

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

### procmon

Name the programs behind each change of DIFF, from Process Monitor logs of the time between its two
snapshots.

| Option                                   | Description                                                                      |
|------------------------------------------|----------------------------------------------------------------------------------|
| `DIFF`                                   | A `.sddiff` file  -  required; it is not changed                                 |
| `LOG...`                                 | Logs of one recording, all PML or all CSV (read in the order given)  -  required |
| `-o, --output FILE`                      | Keep the result in FILE, a `.sdproc` file                                        |
| `--force`                                | Replace an existing result file; needs `-o`                                      |
| `--all-events`                           | Also list reads and failed attempts, marked; they never explain a change         |
| `--user SID`                             | The user whose registry the log calls `HKCU`                                     |
| `--include [noise\|volatile\|self\|all]` | Also report a hidden group of changes; repeatable                                |
| `--json`                                 | Print one JSON document instead of text                                          |

Every change of the diff is judged, the hidden groups too: `yes` (an event made it), `possible` (a
program mapped the file for writing, or `System` wrote it without naming a program) or `no`.

Without `-o` the result is written to a private file in the user's cache folder
(`adapters/store/scratch.py`) and deleted at the end. `application/procmon.py` reads the logs once and
puts every event that changes something into the working store, wherever it happened: a file written
elsewhere can be moved into a root later.

**Names of files.** A log writes a new name with a device prefix (`\??\C:\...`), and one on a network share as
`\??\UNC\server\share\...`. `domain/procmon_paths.py` reads that as `\\server\share\...`, for an event as for a change, so
a snapshot of `\\?\UNC\server\share` meets the log too.

**Lives and nodes.** The working store (`adapters/store/trace.py`) follows names while the events
arrive. A *life* is one stretch of the log in which a name belonged to one file; a *node* is the file
itself, which has one name after the other (rename) or several at once (hard link). What a program did
is counted per life:

```mermaid
flowchart LR
    A["life of a.tmp: written by app.exe"] -->|renamed| B["last life of a.txt"]
    C["earlier life of a.txt: written by indexer.exe"] -->|replaced by| B
    A --- N(("node of the new file"))
    B --- N
    C --- M(("node of the old file"))
```

So the changed `a.txt` names the write to `a.tmp`, and what was done to the file that had its name before
is listed too, marked `earlier`. A deletion only marks a file until it is closed; when an event takes the mark back
(`takes_back_deletion`), whoever sent it, the life goes on and the deletion is no act of the file or its folder. A file
opened with Delete On Close goes all the same: that deletion stays, whatever takes a mark back later. When the name
was made again in between, the event is about the new file. A rename or a deletion of a folder or key also explains what lies below it. A hard
link explains what is under the new name; for the name the file had already it explains changed metadata, such as
the number of names, and is listed beside a change of content without explaining it. The rules are in the module's
docstring, and `Verdict` (`domain/procmon.py`) says which effect explains which change.

**Processes.** Each log numbers its processes anew, so a process is known again by its name, process id, program
path and start time (`process_identity`); it has one row in `processes` for all files of a recording. A CSV has no
start times: there the name, process id and whatever other texts it holds decide.

**Roots the log never names.** A snapshot keeps the spelling of its root, so a root with a short name
(`C:\Users\ALEXAN~1\...`), on a mapped drive or read from a hive file with a name of its own matches nothing in a log.
`application/sightings.py` notes whether any event lies at or below each root: reads, failed attempts and events outside
the time between the snapshots count too, because they show how the log names the place. A root with changes and no
event gives one `log_root_unseen` warning, which names the first three. It is left out when another warning says more
exactly why: no event between the snapshots, no event that changes anything, no folder with a Windows path, or an
unknown `HKCU` for the hives of the users it can be.

**Memory.** Held are one event, one change, the names of the roots, a digest and a number for each process of the logs, and SQLite's page
cache, at most 64 MiB for the working store. Names, acts and changes are on disk. For one event the store looks up
every folder or key around its name by the full path, so a path may have at most 520 names and 32,767 characters: an
event beyond that is left out and counts as damaged, and a change beyond it is `no`. Registry keys lie at most 512
deep, and a path of 260 characters holds at most 130 names.

While the logs are read, a line on stderr says every five seconds how many events were read, only when stderr is a
terminal and not with `--json`; the log gets it in any case.

`--json` data: `kind`, `output` (null without `-o`), `summary` (per category the count of `yes`,
`possible` and `no`), `hidden`, `events` (what was read and left out), `user_sid`, `processes`,
`processes_total` and `rows` (`PROCMON_COLUMNS`). The totals per program, here and in the report, leave out reads and
failed attempts: a program that did nothing else is not among them.

**Exit codes:** 0, 1, 2, 129, 143, 149

### show

List the rows of FILE, a snapshot, a diff or a result of `procmon` (told apart by the file's
content, not its name), one line per row.

| Option                                                                        | Description                                                      |
|-------------------------------------------------------------------------------|------------------------------------------------------------------|
| `FILE`                                                                        | A `.sdsnap`, `.sddiff` or `.sdproc` file  -  required            |
| `--category [added\|deleted\|modified\|silent\|metadata\|type_changed\|self]` | Only changes of this category; repeatable                        |
| `--path GLOB`                                                                 | Only rows whose full path matches GLOB; `*` crosses `/` and `\\` |
| `--limit N`                                                                   | Show at most N rows (N >= 1)                                     |
| `--include [noise\|volatile\|self\|all]`                                      | Also show a hidden group of changes; repeatable                  |
| `--process NAME`                                                              | Only what the program NAME did; case does not matter             |
| `--unexplained`                                                               | Only changes the log does not explain                            |
| `--json`                                                                      | Print one JSON document instead of text                          |

`--category` and `--include` apply to a diff or a result only, `--process` and `--unexplained` to a
result only; given for another file they are a usage error that names its kind.
`--path` is matched case-folded on a case-insensitive root. A snapshot line is `<kind> <path>`, a
diff line `<category> <path> [<changed fields>]`; after the path of a registry value comes its name,
`(Default)` for the nameless one. The line is followed by ` (was <old relative path>)` when the
entry is paired with one whose path in the old snapshot differs in case: the entry or a folder above
it was renamed so, or another one took its place. A line of a result is
`<category> <path> <- <program> (<process id>) <operation> x<events> [<effect>]`, without
` (<process id>)` when the log does not give it, with ` earlier` when it was done to something that
had the name before, and with ` via <old> -> <new>` or ` via <key>` when a move or a key led to the
entry; or `<category> <path> <- not explained`, followed by `; seen: ` and the same words about the
program when the log shows only acts that cannot have made the change. After the lines of a result comes
`user: <SID>`, the user taken for the log's `HKCU`, or `user: not known`; the warnings the run stored in the
result go to stderr, whatever the filters. The last line counts the rows shown and the rows that pass the
filters:

```text
modified /tmp/demo/data/a.txt [content_hash,ctime_ns,mtime_ns,size]
1 of 1 rows
```

`--json` data: `kind` (`snapshot`, `diff` or `procmon`), `total`, `shown`, `rows` (objects with the columns
of the file format below, for a result `PROCMON_COLUMNS`; `changed` is a list), and for a result `user_sid` (null when not known). The
warnings of a result are in the envelope's `warnings`.

**Exit codes:** 0, 1, 2

### export

Write every row of FILE, a snapshot, a diff or a result of `procmon`, to OUT as CSV or JSON Lines.
Every row is written, the hidden groups of changes included; kept text content is never exported.

| Option                  | Description                                                                             |
|-------------------------|-----------------------------------------------------------------------------------------|
| `FILE`                  | A `.sdsnap`, `.sddiff` or `.sdproc` file  -  required, must exist                       |
| `--format [csv\|jsonl]` | `csv` (UTF-8 with a byte order mark) or `jsonl` (one JSON object per line)  -  required |
| `-o, --output OUT`      | The file to write  -  required                                                          |
| `--force`               | Replace an existing output file                                                         |
| `--json`                | Print one JSON document instead of text                                                 |

CSV uses the column names as its header, an empty field for a missing value, `;` to join the
`changed` field names, and puts a `'` before a text value that starts with `=`, `+`, `-`, `@`, a
tab or a carriage return, so a spreadsheet does not run it as a formula. JSON Lines has one
object per line, keys in column order. Human output: `Exported <N> rows to <OUT>`. `--json`
data: `output`, `format`, `kind`, `rows` (the count). The warnings of a result are not repeated; `show`
lists them.

**Exit codes:** 0, 1, 2

---

## Snapshot, diff and result file format

All are SQLite databases (ADR 0002), told apart by `PRAGMA application_id`. A reader refuses a
file whose application id is not the expected one (`StoreFormatError`) or whose
`PRAGMA user_version` it does not know (`SchemaVersionError`, which says to take the snapshot, or
make the comparison, again, and for a newer file to upgrade sysdelta); this release reads snapshot schema 4, diff schema 3 and result schema 1. Every column of every row read
from either kind is checked against its type and vocabulary; a row holding a value its column
cannot hold stops `show`, `diff` or `export` with `StoreFormatError` naming the row kind and
column (`invalid entry row: ...`, `invalid change row: <column> ...`). A change row whose
`root` has no row in the diff's `roots` table stops `show` and `export` the same way
(`invalid change row: root ... has no roots row`), and an entry row whose `root_id` has no row
in the snapshot's `roots` table stops `show`, `export` and `diff`
(`invalid entry row: root_id N has no roots row`).

### Snapshot (`.sdsnap`)

`application_id` 1396986673 (ASCII `SDS1`), `user_version` 4.

- `meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)`, keys: `format` (`sdsnap`),
  `schema_version`, `tool_version`, `host`, `os` (`sys.platform`), `os_release`, `started_utc`,
  `finished_utc` (`YYYY-MM-DDTHH:MM:SS.ffffffZ`), `hash_algorithm`, `atime_policy`
  (`o_noatime_where_permitted` on Linux, else `not_guaranteed`), `options` (JSON:
  `max_hash_size`, `keep_text_under`, `one_file_system`, `signatures`, `excludes`, `system`),
  `self_paths` (JSON list: the output, this run's partial file name, then every other path a
  walk spelled the output as, such as the root's spelling of an output given through a
  symbolic link into a root, each once in the order first seen; `diff` knows the output by it
  where no walk recorded an own entry), `self_programs` (JSON list: on Windows the real paths of the
  Python programs that took the snapshot, else empty; see `own_traces.py`).
- `roots`: `root_id`, `label` (unique), `source_kind` (`live`, `path`, `registry` or `hive`), `os_path`, `fs_type`,
  `case_insensitive`, `capabilities` (JSON list), `entries`, `errors`.
- `files`, primary key `(root_id, match_key, rel_path, name_key)`: `match_key`,
  `rel_path` (`/` separators, `.` for the root itself), `kind` (`file`, `dir`, `symlink`, `other`), `size`, `mode`, `uid`, `gid`,
  `owner`, `grp`, `win_attributes`, `reparse_tag`, `link_target`, `file_id`, `name_key`
  (the hex of the raw name of an entry whose name is not valid text, empty for every other entry),
  `nlink`, `mtime_ns`, `ctime_ns`, `atime_ns`, `birth_ns` (integer nanoseconds; a time outside
  the signed 64-bit range holds the nearest bound of that range), `acl_hash`,
  `acl_text`, `exe_type` (`pe`, `elf`, `macho`, `script`), `signature`, `hash_state` (`hashed`,
  `disabled`, `skipped_size`, `not_applicable`, `error`), `content_hash`, `text_content`,
  `error`, `exact_times` (NULL, or a JSON object naming each time column whose value lies
  outside the signed 64-bit range with its exact nanosecond count as decimal text, such as
  `{"mtime_ns": "10413792000000000000"}`; a reader gives the record that exact value and
  refuses a row whose column does not hold the bound of it). A field the root's source cannot
  provide is NULL. `text_content` is written by `snap` only; `diff`, `show` and `export` never
  read it.

- `own_entries`, primary key `(root_id, rel_path, name_key, role)`: the exact names under which a
  root holds the run's own output (`role` `file`) and the folder it lies in (`role` `folder`),
  spelled like the `files` rows (`rel_path`, `name_key`), a handful per root. The walk reports
  them: every directory row that is the output's folder (device and inode), also one it does not
  enter or cannot list, and the output in it under the name the user gave. A filesystem that
  ignores case or Unicode form may list the output under another name; that name is recorded as
  well, read from the run's own partial file, which exists before the walk, or from an existing
  output `--force` replaces (Windows lists it under the new name; macOS was not measured). The
  second counts only when the folder was listed to its end and shows no other name of that file,
  since a second name is a hard link the user made. A folder the excludes leave out has no row and
  no own entry.

- `registry_keys`: `key_id`, `root_id`, `match_key`, `path` (below the root, empty for the root
  key), `last_write` (the raw 64-bit Windows time, in a signed column: from 2^63 on it is negative
  there), `error`, `unread` (1 when its values and subkeys are not known).
- `registry_values`, primary key `(key_id, match_key, seq)`: `name` (empty for the default value),
  `reg_type`, `size`, `data` (NULL when larger than the snapshot keeps), `data_hash` (SHA-256).

`match_key` of a file is `rel_path`, case-folded on a case-insensitive root. Entries of one root can share it;
each keeps its own row, told apart by `rel_path` and `name_key`. Every read is ordered by `match_key`,
`rel_path`, `name_key`.

A name that a changing directory lists twice is one row: the one without an error, else the one
listed later. `entries` and `errors` count the rows, and `snap` prints these counts.

### Diff (`.sddiff`)

`application_id` 1396982833 (ASCII `SDD1`), `user_version` 3.

- `meta`, keys: `format` (`sddiff`), `schema_version`, `tool_version`, `created_utc`,
  `old_snapshot` and `new_snapshot` (JSON: `path`, `host`, `started_utc`, `finished_utc`,
  `hash_algorithm`, `tool_version`), `self_paths` (JSON list: the union of both snapshots'
  `self_paths`).
  A row is `self` when every side it has is an entry `own_entries` of either snapshot names in that
  root, or a regular file (or the error row of one) at exactly a full path in `self_paths`, or a
  leftover partial file of either (`OwnNames` in `domain/classify.py`); a folder holding the
  output counts only when nothing but its times changed. Names are compared exactly, also on a
  root that ignores case.
- `roots`: `label` (primary key), `old_os_path`, `new_os_path` (NULL on the side that lacks the
  root), `case_insensitive`, `not_comparable` (JSON list of capability names, plus
  `content_hash`).
- `changes`, indexed by `(root, match_key)` (several rows can share it: names that differ only in
  case) and by `category`: `change_id`, `root`,
  `match_key`, `rel_path`, `old_rel_path` (the relative path in the old snapshot when it differs
  from `rel_path`, else NULL), `path` (the full path in the root's spelling), `category`, `noise`,
  `volatile`, `changed` (JSON list of the differing field names; `name` when the entry's own name
  differs), `old_kind`, `new_kind`,
  `old_size`, `new_size`, `old_mtime_ns`, `new_mtime_ns` (NULL for a side without the entry or
  for a time outside the signed 64-bit range: `changed` still names the field, and the
  snapshots keep the exact value), `old_hash`, `new_hash`, and for registry rows `value_name`, `old_type`, `new_type`, `old_data`,
  `new_data`.

### Result of procmon (`.sdproc`)

`application_id` 1396985905 (ASCII `SDP1`), `user_version` 1.

- `meta`, keys: `format`, `schema_version`, `tool_version`, `created_utc`, `diff`, `logs` (JSON list),
  `user_sid` (only when the user behind `HKCU` is known), `events` and `notices` (JSON). `show` refuses a
  result whose `notices` or `user_sid` it cannot read (`invalid result metadata: ...`), an unknown code
  included, so a new code needs a new `user_version`.
- `roots`: `label`, `case_insensitive`.
- `processes`: `process_id`, `name`, `pid`, `parent_pid`, `image_path`, `user`, `command_line`,
  `started`; only the processes a cause names.
- `changes`: one row per change of the diff, copied with `change_id`, `root`, `path`, `value_name`,
  `category`, `noise`, `volatile` and the answer `explained`, so the file can be read without the diff.
- `causes`: one row per change, process, operation and effect: `cause_id`, `change_id`, `process_id`,
  `operation`, `effect`, `events` (how many), `first_time`, `last_time`, `earlier`, `via` (the move or
  key that led to the entry).

### Exported columns

`show` and `export` read the columns `SNAPSHOT_COLUMNS`, `DIFF_COLUMNS` and `PROCMON_COLUMNS` of
`application/models.py`. A snapshot row: `root` (the label), `path`, `rel_path`, `kind`, `size`,
`mode`, `uid`, `gid`, `owner`, `group`, `win_attributes`, `reparse_tag`, `link_target`,
`file_id`, `nlink`, `mtime_ns`, `ctime_ns`, `atime_ns`, `birth_ns`, `acl_hash`, `acl_text`,
`exe_type`, `signature`, `hash_state`, `content_hash`, `error`, `value_name`, `value_type`, `data`. A diff row: `root`, `path`,
`rel_path`, `old_rel_path`, `category`, `noise`, `volatile`, `changed`, `old_kind`, `new_kind`, `old_size`,
`new_size`, `old_mtime_ns`, `new_mtime_ns`, `old_hash`, `new_hash`, `value_name`, `old_type`,
`new_type`, `old_data`, `new_data`. A row of a result, one per change and cause: `root`, `path`,
`value_name`, `category`, `noise`, `volatile`, `explained`, `process`, `pid`, `image_path`, `user`,
`command_line`, `operation`, `effect`, `events`, `first_time`, `last_time`, `earlier`, `via`; for a change
without a cause everything from `process` on is NULL.

A registry row has the kind `key` or `value`; `path` is the full path of the key, `mtime_ns` its
last write, `value_name` is NULL for a key. The data columns hold text for `REG_SZ`,
`REG_EXPAND_SZ` and `REG_LINK`, a number for `REG_DWORD` and `REG_QWORD`, a JSON list for
`REG_MULTI_SZ`, and `hex:` with the bytes for every other type and for data that would not turn back
into the same bytes; NULL means the data was larger than the snapshot keeps.

---

## Departures from the P1 plan

The P1 implementation plan (a working document, not part of this repository) pins names,
signatures, numbers, notices and test names. Each place where the code does otherwise is listed
here with the plan line it departs from, what the code does instead, why, and what a user or
caller sees differently. `tests/test_spec_test_names.py` checks that every test the plan names
exists, or that the test replacing it is named below.

### Walk and snapshot

- **An entry is stored under its own name, and entries are paired by it.** Plan lines 737-745 and
  820 key a row by `match_key` alone and give an entry whose key is taken a longer key made of its name.
  A row's key is `(root_id, match_key, rel_path, name_key)`; `match_key` is only the folded path, and
  the schema is 3, the only one read. `diff` pairs the entries that share a `match_key` by exact name
  first, then the one left on each side as a rename that changed only the case; every other one was
  added or deleted (owner decision, 2026-12-22, Q3 and the design note that followed). Why: which
  entry held the plain key depended on the entries beside it, so a name created or deleted beside a
  case variant was reported as a change of the other one, and a name holding `\x1f` could produce
  another entry's key. Seen: with `--ignore-case`, `A` created beside `a` is `added` and nothing else.
  A name listed twice while its directory changed is one row, not two:
  `test_two_entries_with_one_rel_path_are_both_kept` is replaced by
  `test_a_name_listed_twice_keeps_the_later_row_that_could_be_read`. These tests keep their names and
  check the new keys: `test_two_names_folding_to_one_key_are_both_kept`,
  `test_colliding_keys_do_not_depend_on_arrival_order`,
  `test_three_names_folding_to_one_key_are_all_kept`,
  `test_entries_with_one_rel_path_and_no_distinct_file_id_are_all_kept`,
  `test_root_files_yields_the_stored_key`, `test_an_unknown_schema_version_is_refused`,
  `test_colliding_names_diff_without_a_key_clash`.
- **A rename that changed only the case is a row.** Plan line 591 never compares
  `rel_path` and `name_key`, so on a case-insensitive root such a rename left no trace. The entry whose own name differs
  has `name` among its changed fields and, when nothing else changed, is `metadata`; an entry below a
  renamed folder has no row for that. `old_rel_path` (`show`: `(was ...)`) names the old path of
  every row whose path differs. A content change of an entry whose own name differs is `silent` only
  when the file ids do not show another file. The same goes for a folder above it that differs in
  case, unless this comparison paired that folder under both names and its own file ids are the same or
  one is unknown (`RenamedFolders` in `domain/pairing.py`, which keeps a renamed folder only while
  rows below it can come). A folder deleted and made anew, or copied, in another case is another folder;
  its own row still shows `(was ...)`. Known limit: a file system can give a new folder the file id the
  deleted one just freed; the two then count as one folder.
  Why: owner decisions, 2026-12-23 ("Show the renamed entry", "Only if folder was renamed", "Compare
  the folder's file id"); another
  file put in the place of a case variant, or into a folder that only resembles the first, brings its
  own modification time, which is no sign of tampering. Seen: `metadata /data/A [ctime_ns,name] (was a)`.
  Known limit: a name with an undecodable byte and a name that spells out its escape have the same
  `rel_path`; when one takes the place of the other the row has `name` among its changed fields and no
  `old_rel_path`, because the two paths read the same.
  `test_a_case_insensitive_root_pairs_names_that_differ_in_case` keeps its name and expects the rows
  of the renamed entries.
- **A snapshot records which entries are the tool's own.** Plan lines 777-821 (Task 4) have three
  tables, and plan lines 684-686 give `SnapshotSink` no method for it. The table `own_entries`
  (above), `SnapshotSink.add_own_entries` and the walker's `on_own_entry` keyword add it. Why:
  only the run that writes an output knows its exact name; a later comparison of folded names
  cannot tell it from a user's file whose name differs only in case. Seen:
  `test_a_finished_snapshot_has_the_pinned_schema` expects the fourth table.
- **`diff` decides `self` by these entries.** Plan lines 569-571 and 600-602 give
  `explains_as_self` the entry's `absolute_key` and `self_keys` made of `self_paths`, folded on a
  case-insensitive root. It takes the two records and the root's `OwnNames` instead: a row is `self`
  only when every side it has is an own entry by its exact name, or lies at exactly a full path in
  `self_paths` (owner decision, 2026-12-23: "Also accept the full path"). Why: a user's `OUT.sdsnap` beside
  the output `out.sdsnap` was hidden as `self`, and an output was `added` when the two snapshots
  spelled its root differently; the full path covers a folder the first walk did not record (outside
  its roots, under another label, excluded, below a mount, not listable). An own file is never
  paired with one that is not (owner decision, the design note), so the two are two rows; pairing and
  grouping ask the same `OwnNames.has_files`. Seen: a file created or deleted beside the output under a
  case or Unicode variant of its name is `added` or `deleted`. Known limits: the output
  itself is `added` when it, or its folder, was renamed (also only in case) or moved between the two
  snapshots; and, where the first walk
  did not record the output's folder, when the second one reaches it by another spelling (a link,
  another spelling of the root), when the disk lists the output in another case or Unicode form than
  the one given, or when the stored path holds the escape of an undecodable byte: that text can also
  be a name spelled out, so it decides nothing (on Windows a folder named like `udc80` reads the
  same). A hard link to an output that `--force` replaced, under a
  case or Unicode variant of its name, is left out of that snapshot (the walk takes it for the
  output), so the next diff calls it `added` although it was there.
  `test_self_keys_follow_each_root_s_case_setting` is replaced by
  `test_an_own_entry_counts_in_its_own_root_and_by_its_exact_name` and
  `test_a_file_at_an_output_path_a_snapshot_stored_is_self`; these keep their names and take
  records: `test_a_self_path_is_explained_as_self`,
  `test_the_parent_directory_of_a_self_path_is_self_when_only_its_times_changed`,
  `test_a_parent_directory_with_a_mode_change_is_not_self`,
  `test_a_file_beside_a_self_path_is_not_self`.
- **A directory's row follows its own entries.** Plan line 993 (Task 5, rule 1): "The first
  item is the root itself". The walker yields a directory's row after the entries of its
  listing and before the subdirectories it descends into. Why: plan rule 5 covers a directory
  that cannot be opened, not a listing that fails part way, and a generator cannot change a row
  it has already yielded, so the error of a listing that breaks off could not be set on the row.
  Seen: the order of the walk only; stores key rows by `match_key`. The plan's
  `test_the_root_row_comes_first_and_is_a_directory` is replaced by
  `test_a_directory_row_follows_its_own_entries_and_precedes_its_subdirectories`.
- **A stat failure keeps `name_key`.** Plan lines 1020-1021 (Task 5, rule 5): such a row has
  "every other field None"; plan lines 376-380 (Task 1) define `name_key` for every entry whose
  path below the root is not valid text. The two lines contradict each other; the code follows
  Task 1, because `name_key` is what keeps two entries whose `rel_path` came out equal apart
  (plan line 734). Seen: an error row of an undecodable name carries the hex of its raw name.
- **Each run writes its own partial file.** Plan line 721 (Task 4) and the Task 7 `self_paths`:
  a fixed `<output>.partial`, with a leftover removed first. The writer creates
  `<output>.<random hex>.partial` with an exclusive create (mode 0600 on POSIX), `SnapshotSink`
  gains `partial_path`, and the second `self_paths` entry is that name; nothing removes a
  leftover. Why: the plan is silent on two runs writing one output, and with one fixed name they
  deleted or shared each other's file. Seen: a killed run leaves a uniquely named partial file
  behind, which the next item makes sysdelta's own. Tests kept under their plan name assert the new name:
  `test_nothing_but_the_partial_file_exists_before_finish`,
  `test_meta_carries_the_options_and_self_paths`,
  `test_an_output_inside_the_root_warns_and_is_not_recorded`.
- **Every partial file of an output is sysdelta's own, and `snap` warns of the ones beside its
  output.** Plan line 721 (Task 4) removes a leftover `<output>.partial` before the work, plan
  lines 1340-1342 (Task 7) and Decision 15 make `self_paths` the output and one partial name,
  and plan lines 171 and 285-287 pin the snap notices and the `NoticeCode` values. The code
  treats every file named `<output>.<16 lowercase hex>.partial` in the output's directory as a
  file of that output (`domain.paths.partial_owner`): `diff` reports one as `self`
  (`explains_as_self`, which takes a row of that name as one only when each of its sides is a
  regular file or an error placeholder, so a directory, link, FIFO, socket or device of that name
  and a `type_changed` row stay visible), and `snap`
  lists them beside its output after the walk (`SnapshotSink.leftover_partials`, built on
  `adapters.store.connection.other_partials`, which counts only a regular file, and a name that
  differs from the output's only in case only when the output's spelling finds the same file) and
  gives one `leftover_partials` warning, right after `output_inside_root`, naming the count of
  all of them and the first three paths; it deletes none (owner decision, 2026-12-22, Q2: keep
  the per-run names, mark and warn). The walker leaves out only the run's own output and its own
  current partial file, by name and directory identity (`_Walk.self_file_at`; a name that
  matches only case-folded or normalised also by the entry's own identity), and records every
  other partial file inside a root as a normal row (owner decision, 2026-12-22, Q2 again: record
  other partials and group them as self). A directory that cannot be searched gives the same
  code with the error's type. Why: a partial file of a run still writing looks exactly like a
  killed run's leftover, so deleting one could break a concurrent run, while leaving it unmarked
  showed it as `added` in every later diff of a root holding it; and leaving every such name out
  of the snapshot let anyone who may write into a scanned folder hide a file from it by naming it
  like a partial file. Seen: one more warning code; such a file is a row in `snap` and a `self`
  row in `diff`, hidden from `show` by default, counted under `self` in the summary and listed
  with `--include self`; a directory of that name is recorded and descended, and it and what lies
  below it are ordinary rows. A finished partial file kept by a refused or failed placement is
  such a file too. The tail is matched exactly (16 lowercase hex digits, `.partial` in lower case),
  and in `diff` so is the name before it; a name that is itself a partial name has no partial of
  its own. A user's file named exactly like a partial of an output beside that output is a
  `self` row the same way: recorded, but grouped as the tool's own. The warning names three
  paths and counts the rest, so it stays one line however many runs left files behind.
- **A missing output directory is a `StoreAccessError` caused by `FileNotFoundError`.** Plan
  lines 150-152 and 297: the cause is a `sqlite3.Error`. The exclusive create of the partial
  file fails before SQLite opens anything. `test_a_missing_parent_directory_is_a_store_access_error`
  asserts the `FileNotFoundError` cause.
- **The own output is recognised by identity.** Plan line 936 (`WalkPlan.skip_keys:
  frozenset[str]` of `absolute_key` texts) and line 1350 (`OUTPUT_INSIDE_ROOT` by a text
  compare). `WalkPlan.skip_paths` holds paths that the walker matches by name and directory
  identity, and `output_inside_root` is judged on real paths through the `IsInsideRoot` port.
  Why: an output spelled through a symbolic link into the root was walked and hashed while it
  was written. The plan's `test_skip_keys_remove_an_entry` is replaced by
  `test_skip_paths_remove_an_entry`.
- **`snap` also records its output under the path a walk spells it as.** Plan lines
  1340-1342 (Task 7) and Decision 15 pin `self_paths` at two entries, the output and the partial
  file name; Decision 45 makes every path absolute without resolving a symbolic link. A walker may
  take the optional keyword `on_self_path(skip_path, spelled)` ("A walker may declare optional
  report keywords", below): when the walk lists the directory that holds a skip path (matched by
  device and inode), it reports the root's spelling of that path, and `snap` appends each spelling
  of the output that differs from the output's own text to `self_paths` (owner decision,
  2026-12-22, Q5: record the root spelling). Why: an output given through a symbolic link into a
  root, `-o /opt/link/before.sdsnap` with `/opt/link` pointing at the root, is listed in the
  snapshot under the name the root has for it. Seen: such a snapshot's `self_paths` holds a third
  entry. `diff` reports the file as `self` by its own entry.
- **The tool's own output and partial files are recognised in Unicode composed form.**
  Decision 38: names are compared as the operating system returns them, with no Unicode
  normalisation. When the walker recognises the output and its partial files and when `snap` looks
  for leftover partial files, both sides are
  compared by `own_name_key` (NFC; on a case-insensitive root the canonical caseless form).
  `diff` compares exact names: a snapshot records the spelling the disk lists as an own entry. The
  pairing of entries between two snapshots stays exact (owner decision, 2026-12-22, Q12b: normalise for the tool's own file only). Why: a
  filesystem that lists the decomposed form (HFS+) of the composed name a user typed made
  `snap` record its own output and partial file as rows, warn of its own partial file as a
  leftover, and `diff` report its own output as `added`. Seen: those files are left out and
  `self`. A listed name that differs from the given one in Unicode form or case is left out
  only when it names the same file (`_names_the_own_file`: device and inode of the entry and of
  the skip path, links not followed); on a filesystem that keeps the two spellings apart it is a
  user's file and is recorded (owner decision, 2026-12-22, Q2 again: `snap` leaves out only its
  own output and its own partial file). ASCII names skip the normalisation. A hard link to the
  output or its partial file under such a variant name is the same file and is left out too.
- **`snap` has a `mounts_skipped` notice.** Plan line 171 pins three snap notices. The walker
  reports each directory it does not descend into because it is another filesystem, and `snap`
  warns once (between `signatures_unavailable` and `entry_errors`). Why: a `--system` snapshot
  otherwise leaves out separate mounts without a word. Seen: one more warning code.
- **`mounts_skipped` also names Windows reparse-point directories.** Plan Task 5 rule 2 (plan
  lines 995-998) keeps the walker out of a junction and of every other reparse point below a root,
  and says nothing of telling the user. The walker reports such a directory (a volume mounted
  into a folder, a junction, any directory carrying `FILE_ATTRIBUTE_REPARSE_POINT`) through
  `on_boundary`, with or without `--one-file-system`, and on a run with a Windows root the
  warning reads "... lie on another filesystem or are Windows reparse points (a mounted volume,
  a junction) and were not descended into: ...; give each as its own --path root to include
  it" (owner decision, 2026-12-22, Q13b: use the existing warning). A directory symbolic link
  is a `SYMLINK` row, not a reparse boundary, and is not named. Why: such a folder was one row
  with no contents and no word. Seen: on Windows the warning comes on most runs over a user
  profile, whose root alone holds ten such compatibility junctions on a German Windows test
  machine (`Anwendungsdaten`, `Cookies`, `Recent`, ...); it counts them and names the first
  three. Elsewhere the warning text is unchanged.
- **A pseudo filesystem is recorded but not descended below any root.** Plan lines 1025-1026 and
  Decision 9 apply the pseudo-filesystem rule only to a root that is `/`, by the paths
  `/proc`, `/sys`, `/dev`, `/run`. On Linux the walker also reads the mount table and never
  enters a directory whose device is that of a mount of a type in `PSEUDO_FS_TYPES`
  (`domain/volatile.py`), below any root; the directory itself is a row, and it is not named in
  `mounts_skipped`, with or without `--one-file-system`, since it holds no stored data to
  include as its own root. The type set is the one the kernel and systemd mount at and below
  the four pseudo paths: proc, binfmt_misc, sysfs, cgroup, cgroup2, securityfs, debugfs,
  tracefs, pstore, efivarfs, bpf, configfs, fusectl, selinuxfs, devtmpfs, devpts, mqueue,
  hugetlbfs, nsfs, rpc_pipefs; `tmpfs`, the type of `/run`, is left out because `/tmp` and
  `/dev/shm` hold real files on it. A root that itself lies on such a filesystem is walked on
  its own device (owner decision, 2026-12-22, Q9: skip pseudo filesystems by type; the temp
  areas of K30 keep the plan's rule, Decision 12). Why: a snapshot of a container's root
  folder walked its `proc` and `sys` mounts, thousands of entries that change between any two
  runs. Seen: such a mount is one row with no children and no warning; elsewhere than Linux
  nothing changes. The `/` path rules of Decision 9 are unchanged.
- **The filesystem type of a root given through a symbolic link is that of its target.** Plan
  lines 969-971 (`fs_type` from the longest mount point that is a path prefix of `os_path`) and
  Decision 45 (no symbolic link is resolved). `describe_root` resolves the path with
  `os.path.realpath` for this lookup only; the stored `os_path` stays as given (owner decision,
  2026-12-22, Q15: resolve for this lookup only). Why: the walk reads the target's filesystem,
  so the type of the filesystem holding the link described a disk that was not scanned. Seen:
  `fs_type` of such a root names the target's filesystem.
- **A walker may declare optional report keywords.** Plan lines 952-953 pin
  `WalkFiles(root, *, plan)`. The port keeps that signature; a walker may also declare
  `on_boundary(path)`, `on_self_path(skip_path, spelled)` and `on_own_entry(entry)`
  (`ReportingWalkFiles`, the type `make_walker` returns, declares each with a no-op default), and `take_snapshot` passes each
  callback only to a walker whose signature names it (or takes `**kwargs`), read with
  `inspect.signature` (owner decision, 2026-12-22, Q8: an optional keyword with a no-op default).
  Why: they were required keywords, so a walker written to the pinned signature failed with
  `TypeError` when `snap` called it. Seen: such a walker snapshots its root, and `snap` then has
  no `mounts_skipped` warning, no extra `self_paths` entry and no `own_entries` row from it; the real walker reports as
  before, and called with `(root, plan=...)` alone it reports nothing.
- **File times outside a signed 64-bit integer keep their exact value beside the column.**
  Plan line 808 (`mtime_ns INTEGER` holding `st_mtime_ns`) and plan line 197 (file times are
  integer nanoseconds). The column holds the nearest bound of the 64-bit range and the new
  `files.exact_times` column the exact count as decimal text; the snapshot schema was raised for it (owner
  decision, 2026-12-22, Q6: store a marker). Why: a time such as `touch -d 2300-01-01` made the
  store write fail with an uncaught `OverflowError`, and storing it as NULL instead made two
  such times compare as unknown, so a change between them went unreported. Seen: a change
  between two times past 2262 is a `metadata` row naming the field; the `.sddiff` mtime columns
  of such a row are NULL (plan lines 1622-1623 keep them 64-bit integers).
- **`silent` needs a known mtime on both sides.** Plan line 592: `silent` when
  `old.mtime_ns == new.mtime_ns`. Two unknown times (a source without an mtime) would call a real content change silent, the sign of
  tampering; with an unknown time it is `modified`.
- **Kept text is bounded by 64 MiB, beside the count bounds.** Plan lines 1346-1348 bound the
  files read ahead and the rows of a batch by count only. A batch is also written once its kept
  text reaches 64 MiB, and no more files are read ahead than may keep 64 MiB of text. Why: with
  `hash_workers` up to 64 and `keep_text_under` up to 16 MiB the count bounds allow about 2 GiB
  in flight. No output is held back.
- **The snapshot readers do not load kept text.** Plan lines 843-844: a record with every field
  set comes back equal from the reader. `files()` and `root_files()` leave `text_content` None;
  the text `--keep-text-under` kept stays in the table, and `diff`, `show` and `export` do not
  use it (owner decision, 2026-12-22, Q14: keep skipping, state it). Why: loading it made a
  diff of a large store several times slower. Seen: a record read back cannot tell a kept text
  from "no text kept"; a later feature that shows kept text reads it from the table itself.
  `test_records_round_trip_through_the_reader` asserts every field except the text and reads
  the text from the table.
- **`SnapshotPorts.content_reader` replaces `read_content`.** Plan line 1323. The field is a
  factory that takes the run's stop check and returns the `ReadContent` reader; the stop check
  is no parameter of `ReadContent` (whose argument changed for the device, below). Why: a read must end when Ctrl+C arrives, and the
  pinned `ReadContent` signature has no room for the stop check, so it is bound when the reader
  is made, once per run. Callers: the composition root and the tests; no published API builds
  `SnapshotPorts`.
- **Exclude rules compare case as the root says on every operating system.** Plan lines
  1028-1032 fold pattern and path only on a case-insensitive root. igittigitt 2.8 folds case by
  default on macOS and Windows, so the walker builds its parser with `fold_case=False` and does
  the folding itself on a case-insensitive root. Seen: `--exclude "*.TMP"` on a root taken as
  case-sensitive no longer removes `a.tmp` on macOS and Windows.
- **A walk yields a `WalkedEntry`, and `ReadContent` takes it.** Plan line 953 pins
  `WalkFiles` as yielding `tuple[str, FileRecord]` and line 1169 pins
  `ReadContent(path, record, *, plan)`. The walker yields `WalkedEntry(os_path, record,
  device)`, the device being the `st_dev` of the same stat call that gave `file_id`, and the
  reader takes that entry and refuses a file whose `(st_dev, st_ino)` is not the walked pair
  (`FileReplacedError`) (owner decision, 2026-12-22, Q16: also compare the disk). Why: inode
  numbers are unique per device only, so a file on another
  filesystem (one mounted over a directory between the walk and the read) could carry the
  walked inode, size and mtime and be hashed under the walked row. The device is not stored:
  `FileRecord` and the snapshot format are unchanged. Seen: such a file is an error row; callers
  of the two ports and the test fakes pass the entry.

### Output files and stores

- **The final placement does not replace an output that appeared during the run.** Plan
  line 754: `finish` renames the partial file onto the output with `Path.replace`. Without
  `--force` the placement is `os.link` plus removal of the partial name on POSIX, `Path.rename`
  on Windows, and a check followed by a rename where the filesystem has no hard links. Why:
  plan line 1644 ("an existing file with `OutputExistsError` unless force") cannot hold for a
  file created after the check before the work. Seen: such a run ends with `OutputExistsError`
  and keeps its finished partial file (next item); a dangling symbolic link at the output is
  refused without `--force` before the work starts.
- **A refused or failed final placement keeps the finished file.** Plan lines 1365-1367 and
  1647: after any failure neither the output nor the partial file remains. When only the rename
  onto the output fails (a Windows rename refused while the old output is open elsewhere, a
  directory at the output) or is refused (an output that appeared during the run, without
  `--force`), `snap`, `diff` and `export` keep the complete partial file and end the error
  message with `; the finished <snapshot|diff|export> is kept as <path> (rename it yourself, or
  delete it)` (owner decisions, 2026-12-22: Q12 first part, keep the complete partial; and for
  the output that appeared during the run, "Keep it here too"). A
  failure before the content is complete, or a Ctrl+C during the rename, still removes it, and a
  partial file that vanished before the rename is not named. Why: a long run's work was lost at
  its last step, and only the rename failed. Seen: the error names a file that stays beside the
  output until the user renames or deletes it, and the next `snap` of that output warns of it as
  `leftover_partials`; the exception type and exit code are unchanged.
- **A UNC output is opened through a URI SQLite accepts.** Plan line 145:
  `sqlite3.connect(path.as_uri(), uri=True)`. The URI is still built by `Path.as_uri()`, and an
  authority in it (`file://server/share/x.sdsnap`) is moved into the path behind an empty one
  (`file:////server/share/x.sdsnap`). Why: SQLite refuses every URI authority but an empty one
  and `localhost`, so the literal call cannot open a file on a share.
- **Further refusals at the output.** Plan line 721 refuses an existing output without
  `--force`. The code also refuses, even with `--force`, an output that is not a regular file,
  and `diff` and `export` refuse an output that is one of their inputs, checked before the
  existing-file check (so `-o <input>` without `--force` reports `StoreAccessError`, not
  `OutputExistsError`). Store files are created with mode 0600 on POSIX and with rights for
  their user, administrators and the system on Windows.
- **`diff` warns with `options_differ` for options that change the entry set or keep files
  from a content compare, before `unpaired_root`.** Plan lines 171-172 and Task 8 rule 6 name
  `unpaired_root` as the only `diff` notice, and plan lines 285-287 pin four `NoticeCode`
  values; the code has `options_differ` as a further one (owner decisions, 2026-12-22: Q1, keep
  it, worded per option; Q1 again, "Warn for hash options too"). `diff` gives one
  `options_differ` per differing `one_file_system` or `excludes`, in that order, then one per
  differing `hash_algorithm` or `max_hash_size`, in that order, then the `unpaired_root` notices
  in ascending label order. Why: a snapshot pair taken with different exclude rules, or one
  staying on its filesystem where the other did not, reports entries as `added` or `deleted`
  that did not change on disk; a pair hashed differently cannot compare some or all files by
  content, so a content change that kept size and modification time (`silent` under equal
  options) shows only as `metadata` or not at all. Nothing else in the output says so. Seen: an
  extra warning naming the option and what it does to the diff; no warning for
  `keep_text_under`, `signatures` and `system`.
- **The `max_hash_size` warning needs hashing on both sides.** The owner's answer asks for a
  warning when `--max-hash-size` differs; the code gives it only when both snapshots hash with
  the same algorithm. Why: under different algorithms no content is compared and the
  `hash_algorithm` warning already says so, and with `--hash none` on both sides neither limit
  hashed a file, so the warning would name a loss that does not happen. Seen: no second warning
  beside the `hash_algorithm` one, and none for a pair taken with `--hash none` twice.
- **`diff` repeats `entry_errors`, after `unpaired_root`.** Plan line 171 names `unpaired_root`
  as the only `diff` notice; the code also gives one `entry_errors` per input snapshot that
  recorded read errors, the old one first, naming the side and the count (owner decision,
  2026-12-22, Q13 first part: repeat snap's warning). Why: a directory readable in one snapshot
  and unlistable in the other turns its children into `added` or `deleted` rows for files that
  still exist, and `diff` said nothing of it. Seen: an extra warning; the rows still carry
  `added` or `deleted`.

### Diff classification

- **An error placeholder is compared by its error, before the kind rule.** Plan lines
  579-583 (rule 3): `old.kind != new.kind` -> `TYPE_CHANGED` comes before any other check.
  When either side is the row of an entry the walk could not stat (kind `other`, an error, no
  other field), the pair is `metadata` with `changed == ("error",)`; two such rows with the
  same error are unchanged (owner decision, 2026-12-22, Q4: a new rule for error rows). A
  readable entry whose content or listing failed keeps its real kind and is not such a row.
  Why: the placeholder's kind and every other field are unknown, not different, so a file
  unreadable in one snapshot (no search permission on its directory) or deleted between its
  directory's listing and its stat was reported as a kind change `file` <-> `other`. Seen:
  such a row is `metadata` with `["error"]` instead of `type_changed` with `["kind"]`; its
  `old_kind` and `new_kind` still show what each snapshot stored.

### Conditions the plan does not carry

- A file whose identity (device and inode), size or mtime at the content read differ from what
  the walk recorded is stored as an error row (`FileReplacedError`, `FileChangedError`) without hash and text,
  instead of hashing other bytes than the row describes. A path that is no longer a regular
  file when the read opens it (a FIFO swapped in) is an error row (`NotRegularFileError`).
- A directory replaced between its parent's listing and its own is not listed: its row carries
  `DirectoryChangedError`, so the walk never follows a link out of the root.
- A file that keeps text keeps at most its walked size; a read that returns more drops the
  text. A file the walk recorded without a size (a `/proc` file reporting 0) therefore keeps no
  text.
- `show` and `export` refuse a `.sddiff` change row whose root has no `roots` row
  (`StoreFormatError`) instead of leaving the row out.
- `ContentPlan` refuses `chunk_bytes` below 1; the `[snapshot] read_chunk_bytes` setting already
  starts at 4096, so only library use can reach it.

### Exit codes and the command line

- **The bundled console log level is WARNING (owner's decision Q17).** Plan lines 214-215
  allow only `Warning:` and `Error:` lines on stderr without `--json`; the CLI template's bundled
  `90-logging.toml` set `console_level = "INFO"`, so `snap`, `diff`, `show` and `export` also
  wrote their INFO log lines (`Taking snapshot`) there. The bundled level is now `WARNING`, and
  the four commands log their `... failed` record at INFO, so a failure is one `Error:` line and
  not also a WARN line. The level is a setting for every command: `info`, `hello`,
  `config-deploy` and `config-generate-examples` (kept from the template) no longer print their
  INFO lines by default either; `logdemo` builds its own runtime and is unchanged.
  `LOG_CONSOLE_LEVEL=INFO` or `--set lib_log_rich.console_level=INFO` brings every INFO line
  back, the `... failed` records included. A refused `[lib_log_rich]` section or `LOG_*`
  variable starts logging with lib_log_rich's own defaults at the same bundled level (WARNING),
  a valid `LOG_CONSOLE_LEVEL` still winning over it, so a refused setting never brings back the
  INFO lines this decision turned off; `snap` and `diff` read the configuration and stop with
  exit 78 then, while `show` and `export` run on and write no INFO line.

### Lint

- **One inline suppression remains in `src`.** Plan lines 76-77: a ruff finding is solved in
  the code. Plan line 474 pins `VOLATILE_ROOT_PREFIXES` as the literal tuple
  `("/tmp/", "/var/tmp/", "/var/cache/", "/windows/temp/")`, and ruff S108 and bandit B108
  flag every string literal that starts with a temp directory, though these prefixes are only
  compared with stored relative paths and never opened. Keeping the pinned literal needs the
  `# noqa: S108  # nosec B108` on that line in `domain/volatile.py`; the alternatives are a
  project-wide rule change or a second spelling of the tuple.

### Kept as the plan says

The owner was asked about each of these and chose to keep the behaviour the plan pins; none is
a departure.

- **Temp areas below a root other than the filesystem root are not volatile.** Plan line 474
  (`VOLATILE_ROOT_PREFIXES`) and Decision 12: the temp-directory prefixes `/tmp/`, `/var/tmp/`,
  `/var/cache/` and `/windows/temp/` mark a row volatile only under a root that is a filesystem
  root, and the macOS temp locations (`/private/tmp`, `/var/folders/...`) are none of the
  fixed markers (owner decision, 2026-12-22, Q9: K30 stays as the plan says). Seen: under
  `--path /var` the rows of `tmp/` are ordinary rows, shown by default.
- **The `hidden:` line counts every hidden group, whatever `--include` shows.** Plan line 610:
  "The second result does not depend on `include`" (owner decision, 2026-12-22, Q11: keep,
  spec-conform). Seen: with `--include volatile` the volatile rows are listed and still counted
  under `hidden:`, so the totals stay comparable whatever is included.
- **One directory snapped with and without `--ignore-case` under default labels is diffed as
  two unpaired roots.** Decision 6 and plan line 1650 refuse a label captured
  case-insensitive in one snapshot and case-sensitive in the other (`RootMismatchError`), and
  Decision 5 case-folds a default label on a case-insensitive root. A path holding an upper-case
  letter therefore gets two different default labels, which pair with nothing: `diff` reports
  every entry of both as `added` and `deleted` with one `unpaired_root` warning each, and does
  not refuse (owner decision, 2026-12-22, Q10: keep as is). A path without upper-case letters
  keeps one label and is refused as Decision 6 says.

### Known behaviour without a notice of its own

- **An owner or group name that cannot be looked up gives `metadata` rows.** Plan lines
  1006-1007: `owner` and `group` are the names from `pwd` and `grp`, None when the id has no
  entry. When a name cannot be looked up while one snapshot is taken (an account removed, a
  directory service that does not answer) and can in the other, every entry of that owner or
  group differs in that field, and `diff` reports each as `metadata` with `owner` or `group`
  in `changed`, though the numeric `uid` and `gid` did not change. No warning names the cause
  (owner decision, 2026-12-22, Q13 last part: document it, no code change).
- **File times on FAT and exFAT can move by an hour across a daylight saving change on
  Windows.** These filesystems store local time, and Windows is said to convert it with the
  daylight saving offset in force when it is read (not verified here). Between two snapshots
  taken on either side of a daylight saving change every file time of such a disk would then
  move by one hour, and `diff` reports each file as `metadata` with `mtime_ns` among the
  `changed` fields, content unchanged. No warning names the cause (owner decision,
  2026-12-22, Q13 last part: document it, no code change).

- **A registry value whose name holds a backslash does not explain the last write of its key.** A log
  joins key and value name with a backslash, so for a value `a\b` of the key `App` the event names
  `App\a\b`, and the working store takes `App\a` for its key. The change of the value itself is
  explained, the `metadata` row of the key `App` is not. That row is `noise` and hidden by default.

### Open questions (not decided)

These are known, left as they are, and wait for the work named with each:

- **The exit code of Ctrl+C** ("Exit Codes" above). The exit path in `adapters/cli/main.py`
  is the CLI template's. Waits for a fix in the CLI template, `bitranox_template_py_cli`, that
  maps an `Abort` caused by a `KeyboardInterrupt` to the interrupt code, which is then taken
  into sysdelta (owner decision, 2026-12-22, Q7: template first).
- **A stdout reader that goes away** ("Exit Codes" above). The helpers a fix needs already live
  inside `lib_cli_exit_tools`. Waits for the fix in `lib_cli_exit_tools` or the CLI template,
  taken into sysdelta together with the Ctrl+C fix (owner decision, 2026-12-22, Q18: shared
  code first).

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

**Last Updated:** 2026-12-26 (`procmon`, its result file and its exit codes; departures from the P1 plan, behaviour kept as the plan says, known behaviour, open questions, exit codes of Ctrl+C and a closed stdout)
