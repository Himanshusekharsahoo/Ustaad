# `debug` Toolkit

**Purpose:** Offline developer diagnostics.
**Availability:** Active (`6` offline commands)

## Command Inventory

| Command | Status | Summary |
|---|---|---|
| [`ustaad debug encode`](#ustaad-debug-encode) | Active | Execute the `debug.encode` command. |
| [`ustaad debug headers`](#ustaad-debug-headers) | Active | Execute the `debug.headers` command. |
| [`ustaad debug jwt`](#ustaad-debug-jwt) | Active | Execute the `debug.jwt` command. |
| [`ustaad debug regex`](#ustaad-debug-regex) | Active | Execute the `debug.regex` command. |
| [`ustaad debug timestamp`](#ustaad-debug-timestamp) | Active | Execute the `debug.timestamp` command. |
| [`ustaad debug url`](#ustaad-debug-url) | Active | Execute the `debug.url` command. |

## Toolkit Safety & Limitations

- Runs 100% offline with bounded input sizes and zero network calls.

## Command Reference

### `ustaad debug encode`

- **Status:** Active
- **Purpose:** Execute the `debug.encode` command.
- **Syntax:** `ustaad debug encode [OPTIONS]`

#### Arguments & Options

```text
Usage: ustaad debug encode [OPTIONS]

Options:
  --value <str>
  --input <str>
  --stdin
  --encoding <str>         [default: base64]
  --operation <str>        [default: encode]
  -o, --output <str>
  --preview
  --strict / --permissive  [default: strict]
  --format <str>           [default: human]
  --help                   Show this message and exit.
```

#### Examples (Syntax-Verified)

```bash
ustaad debug encode --help
ustaad debug encode --format json
```

#### Output & Exit Behavior

Writes structured results to `stdout` (supporting `--format` where listed above) and diagnostics to `stderr`. See [Command Reference](../command-reference.md) for the shared exit-code contract (`0..6`, `130`).

### `ustaad debug headers`

- **Status:** Active
- **Purpose:** Execute the `debug.headers` command.
- **Syntax:** `ustaad debug headers [OPTIONS]`

#### Arguments & Options

```text
Usage: ustaad debug headers [OPTIONS]

Options:
  --value <str>
  --input <str>
  --stdin
  --format <str>  [default: human]
  --help          Show this message and exit.
```

#### Examples (Syntax-Verified)

```bash
ustaad debug headers --help
ustaad debug headers --format json
```

#### Output & Exit Behavior

Writes structured results to `stdout` (supporting `--format` where listed above) and diagnostics to `stderr`. See [Command Reference](../command-reference.md) for the shared exit-code contract (`0..6`, `130`).

### `ustaad debug jwt`

- **Status:** Active
- **Purpose:** Execute the `debug.jwt` command.
- **Syntax:** `ustaad debug jwt [OPTIONS]`

#### Arguments & Options

```text
Usage: ustaad debug jwt [OPTIONS]

Options:
  --token <str>
  --input <str>
  --stdin
  --format <str>  [default: human]
  --help          Show this message and exit.
```

#### Examples (Syntax-Verified)

```bash
ustaad debug jwt --help
ustaad debug jwt --format json
```

#### Output & Exit Behavior

Writes structured results to `stdout` (supporting `--format` where listed above) and diagnostics to `stderr`. See [Command Reference](../command-reference.md) for the shared exit-code contract (`0..6`, `130`).

### `ustaad debug regex`

- **Status:** Active
- **Purpose:** Execute the `debug.regex` command.
- **Syntax:** `ustaad debug regex [OPTIONS]`

#### Arguments & Options

```text
Usage: ustaad debug regex [OPTIONS]

Options:
  --pattern <str>           [required]
  --text <str>
  --input <str>
  --stdin
  --flags <str>
  --replacement <str>
  --timeout-ms <int range>  [default: 2000; 1<=x<=5000]
  --format <str>            [default: human]
  --help                    Show this message and exit.
```

#### Examples (Syntax-Verified)

```bash
ustaad debug regex --help
ustaad debug regex --format json
```

#### Output & Exit Behavior

Writes structured results to `stdout` (supporting `--format` where listed above) and diagnostics to `stderr`. See [Command Reference](../command-reference.md) for the shared exit-code contract (`0..6`, `130`).

### `ustaad debug timestamp`

- **Status:** Active
- **Purpose:** Execute the `debug.timestamp` command.
- **Syntax:** `ustaad debug timestamp [OPTIONS] {value}`

#### Arguments & Options

```text
Usage: ustaad debug timestamp [OPTIONS] {value}

Arguments:
  value <str>  [required]

Options:
  --unit <str>      [default: auto]
  --timezone <str>
  --other <str>
  --relative
  --format <str>    [default: human]
  --help            Show this message and exit.
```

#### Examples (Syntax-Verified)

```bash
ustaad debug timestamp --help
ustaad debug timestamp --format json
```

#### Output & Exit Behavior

Writes structured results to `stdout` (supporting `--format` where listed above) and diagnostics to `stderr`. See [Command Reference](../command-reference.md) for the shared exit-code contract (`0..6`, `130`).

### `ustaad debug url`

- **Status:** Active
- **Purpose:** Execute the `debug.url` command.
- **Syntax:** `ustaad debug url [OPTIONS]`

#### Arguments & Options

```text
Usage: ustaad debug url [OPTIONS]

Options:
  --url <str>
  --input <str>
  --stdin
  --format <str>  [default: human]
  --help          Show this message and exit.
```

#### Examples (Syntax-Verified)

```bash
ustaad debug url --help
ustaad debug url --format json
```

#### Output & Exit Behavior

Writes structured results to `stdout` (supporting `--format` where listed above) and diagnostics to `stderr`. See [Command Reference](../command-reference.md) for the shared exit-code contract (`0..6`, `130`).

## Related Documentation

[Command Reference](../command-reference.md) · [Getting Started](../getting-started.md)
