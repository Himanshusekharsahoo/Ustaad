# Frequently Asked Questions (FAQ)

### Is USTAAD completely offline?
All local toolkits (files, code, text, JSON, CSV, logs, Markdown, Git, project, env, deps, secrets, snapshot, system, scaffold, workflow, debug, cleanup) run offline with zero telemetry. The `api` toolkit is the explicit exception when you invoke authorized HTTP requests, and `pip install` requires access to dependencies or a local wheelhouse.

### Can USTAAD overwrite my existing files?
No. File-creating commands (`json format`, `text normalize`, `md clean`, `scaffold create`, etc.) refuse to overwrite existing files or directories.

### Why are `cleanup execute`, `cleanup history`, and `cleanup restore` disabled?
Those commands are intentionally disabled until full cross-platform transaction and recovery acceptance is completed. `cleanup scan` and `cleanup preview` are available for safe, read-only inspection.

### How can I install USTAAD today?
USTAAD (`0.1.0.dev0`) is not yet published on PyPI. Install it inside a virtual environment from an authorized local source checkout or a locally built wheel. See the [Installation Guide](installation.md).

### Why does `--created-within` exclude files on Linux?
Python's standard `stat` on Linux does not expose file birth timestamps, and USTAAD never treats POSIX `st_ctime` (inode/metadata change time) as creation time. See [Known Limitations](known-limitations.md).

### How do I get machine-readable output?
Pass `--format json` to supported commands to receive a versioned JSON envelope on `stdout` with diagnostics separated onto `stderr`.
