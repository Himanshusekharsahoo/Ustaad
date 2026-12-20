# Getting Started with USTAAD

USTAAD (**Your Everyday Developer Companion**) is a lightweight, offline-first, cross-platform CLI toolkit for Python `3.11+` on Windows, Linux, and macOS.

## Design Philosophy

1. **Offline-first:** Local toolkits run without network access or telemetry. Only `ustaad api` performs explicitly authorized HTTP requests.
2. **Read-only by default:** Inspection commands (`files find`, `code stats`, `git status`, `secrets scan`, `cleanup scan`, etc.) never modify your workspace.
3. **Non-overwriting outputs:** Commands that write files (`json format`, `text normalize`, `md clean`, `scaffold create`) refuse to overwrite existing files or directories.
4. **Link and boundary safety:** USTAAD checks path identity, refuses unsafe symbolic links and Windows NTFS junctions, and blocks traversal into protected system paths.
5. **Deterministic output and exit codes:** Every command separates `stdout` (data) from `stderr` (errors/diagnostics) and returns a standardized `ExitCode`.

## Entry Points

You can invoke USTAAD either via the installed console script or as a Python module:

```bash
ustaad --help
python -m ustaad --help
```

To launch menu-driven interactive mode:

```bash
ustaad interactive
```

## Output Formats

Most toolkit commands support `--format` with:

- `human` (default): Readable terminal output with automatic ANSI color suppression when `NO_COLOR` is set or output is piped.
- `plain`: Plain text without Rich styling.
- `json`: Versioned JSON envelope (`schema_version`, `command_id`, `data`, `findings`, `errors`, `warnings`, `limitations`) suitable for scripting and pipelines.

## Standardized Exit Codes

| Code | Name | Meaning |
|---:|---|---|
| `0` | `SUCCESS` | Operation completed successfully |
| `1` | `VALIDATION_FAILURE` | Input or rule validation failed |
| `2` | `USAGE_ERROR` | Invalid CLI syntax, option, or argument |
| `3` | `INPUT_ERROR` | Missing or unreadable input file/target |
| `4` | `SAFETY_REFUSAL` | Refused by safety, authorization, link, or budget policy |
| `5` | `EXTERNAL_FAILURE` | External tool or network request failed |
| `6` | `PARTIAL_FAILURE` | Completed with incomplete or skipped items |
| `130` | `USER_INTERRUPTED` | Cancelled by user (`Ctrl+C`) |

## Next Steps

- [Installation Guide](installation.md)
- [Quick Start](quick-start.md)
- [Configuration](configuration.md)
- [Command Reference](command-reference.md)
