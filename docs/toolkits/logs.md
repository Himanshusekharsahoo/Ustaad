# `logs` Toolkit

**Purpose:** Log analysis and search utilities.
**Availability:** Active (`5` read-only commands)

## Command Inventory

| Command | Status | Summary |
|---|---|---|
| [`ustaad logs analyze`](#ustaad-logs-analyze) | Active | Analyze log structure and error patterns read-only. |
| [`ustaad logs errors`](#ustaad-logs-errors) | Active | Extract errors and fatal log entries safely. |
| [`ustaad logs filter`](#ustaad-logs-filter) | Active | Filter log entries by severity, literal text, and timestamps. |
| [`ustaad logs search`](#ustaad-logs-search) | Active | Search original decoded log lines literally with optional context. |
| [`ustaad logs stats`](#ustaad-logs-stats) | Active | Calculate structured log statistics read-only. |

## Toolkit Safety & Limitations

- Strictly read-only, streaming/bounded processing, and literal search without unsafe regex backtracking.

## Command Reference

### `ustaad logs analyze`

- **Status:** Active
- **Purpose:** Analyze log structure and error patterns read-only.
- **Syntax:** `ustaad logs analyze [OPTIONS] {INPUT}`

#### Arguments & Options

```text
Usage: ustaad logs analyze [OPTIONS] {INPUT}

  Analyze log structure and error patterns read-only.

Arguments:
  INPUT <str>  [required]

Options:
  --log-format <str>           Input format: auto, plain, timestamped, python,
                               jsonl, access, or syslog.  [default: auto]
  --top <int range>            Number of top error patterns (0-100).  [default:
                               10; 0<=x<=100]
  --format [plain|human|json]  Result output format: plain, human, or json.
                               [default: human]
  --help                       Show this message and exit.
```

#### Examples (Syntax-Verified)

```bash
ustaad logs analyze --help
ustaad logs analyze --format json
```

#### Output & Exit Behavior

Writes structured results to `stdout` (supporting `--format` where listed above) and diagnostics to `stderr`. See [Command Reference](../command-reference.md) for the shared exit-code contract (`0..6`, `130`).

### `ustaad logs errors`

- **Status:** Active
- **Purpose:** Extract errors and fatal log entries safely.
- **Syntax:** `ustaad logs errors [OPTIONS] {INPUT}`

#### Arguments & Options

```text
Usage: ustaad logs errors [OPTIONS] {INPUT}

  Extract errors and fatal log entries safely.

Arguments:
  INPUT <str>  [required]

Options:
  --log-format <str>              Input format: auto, plain, timestamped,
                                  python, jsonl, access, or syslog.  [default:
                                  auto]
  --include-warnings / --no-include-warnings
                                  [default: no-include-warnings]
  --unique / --no-unique          [default: no-unique]
  --limit <int range>             Explicit entry limit (default: 100 preview,
                                  all on export).  [0<=x<=10000]
  -o, --output <str>
  --dry-run / --no-dry-run        [default: no-dry-run]
  --format [plain|human|json]     Result output format: plain, human, or json.
                                  [default: human]
  --help                          Show this message and exit.
```

#### Examples (Syntax-Verified)

```bash
ustaad logs errors --help
ustaad logs errors input.txt --output output.txt --dry-run
```

#### Output & Exit Behavior

Writes structured results to `stdout` (supporting `--format` where listed above) and diagnostics to `stderr`. See [Command Reference](../command-reference.md) for the shared exit-code contract (`0..6`, `130`).

### `ustaad logs filter`

- **Status:** Active
- **Purpose:** Filter log entries by severity, literal text, and timestamps.
- **Syntax:** `ustaad logs filter [OPTIONS] {INPUT}`

#### Arguments & Options

```text
Usage: ustaad logs filter [OPTIONS] {INPUT}

  Filter log entries by severity, literal text, and timestamps.

Arguments:
  INPUT <str>  [required]

Options:
  --log-format <str>              Input format: auto, plain, timestamped,
                                  python, jsonl, access, or syslog.  [default:
                                  auto]
  --level <list[str]>
  --contains <str>
  --ignore-case / --no-ignore-case
                                  [default: no-ignore-case]
  --since <str>
  --until <str>
  --invert / --no-invert          [default: no-invert]
  --limit <int range>             Explicit entry limit (default: 100 preview,
                                  all on export).  [0<=x<=10000]
  -o, --output <str>
  --dry-run / --no-dry-run        [default: no-dry-run]
  --format [plain|human|json]     Result output format: plain, human, or json.
                                  [default: human]
  --help                          Show this message and exit.
```

#### Examples (Syntax-Verified)

```bash
ustaad logs filter --help
ustaad logs filter input.txt --output output.txt --dry-run
```

#### Output & Exit Behavior

Writes structured results to `stdout` (supporting `--format` where listed above) and diagnostics to `stderr`. See [Command Reference](../command-reference.md) for the shared exit-code contract (`0..6`, `130`).

### `ustaad logs search`

- **Status:** Active
- **Purpose:** Search original decoded log lines literally with optional context.
- **Syntax:** `ustaad logs search [OPTIONS] {INPUT} {QUERY}`

#### Arguments & Options

```text
Usage: ustaad logs search [OPTIONS] {INPUT} {QUERY}

  Search original decoded log lines literally with optional context.

Arguments:
  INPUT <str>  [required]
  QUERY <str>  [required]

Options:
  --log-format <str>              Input format: auto, plain, timestamped,
                                  python, jsonl, access, or syslog.  [default:
                                  auto]
  --ignore-case / --no-ignore-case
                                  [default: no-ignore-case]
  --context <int range>           [default: 0; 0<=x<=20]
  --limit <int range>             [default: 100; 0<=x<=10000]
  --level <list[str]>
  --format [plain|human|json]     Result output format: plain, human, or json.
                                  [default: human]
  --help                          Show this message and exit.
```

#### Examples (Syntax-Verified)

```bash
ustaad logs search --help
ustaad logs search --format json
```

#### Output & Exit Behavior

Writes structured results to `stdout` (supporting `--format` where listed above) and diagnostics to `stderr`. See [Command Reference](../command-reference.md) for the shared exit-code contract (`0..6`, `130`).

### `ustaad logs stats`

- **Status:** Active
- **Purpose:** Calculate structured log statistics read-only.
- **Syntax:** `ustaad logs stats [OPTIONS] {INPUT}`

#### Arguments & Options

```text
Usage: ustaad logs stats [OPTIONS] {INPUT}

  Calculate structured log statistics read-only.

Arguments:
  INPUT <str>  [required]

Options:
  --log-format <str>           Input format: auto, plain, timestamped, python,
                               jsonl, access, or syslog.  [default: auto]
  --group-by <str>
  --format [plain|human|json]  Result output format: plain, human, or json.
                               [default: human]
  --help                       Show this message and exit.
```

#### Examples (Syntax-Verified)

```bash
ustaad logs stats --help
ustaad logs stats --format json
```

#### Output & Exit Behavior

Writes structured results to `stdout` (supporting `--format` where listed above) and diagnostics to `stderr`. See [Command Reference](../command-reference.md) for the shared exit-code contract (`0..6`, `130`).

## Related Documentation

[Command Reference](../command-reference.md) · [Getting Started](../getting-started.md)
