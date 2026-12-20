# `system` Toolkit

**Purpose:** Read-only system diagnostics.
**Availability:** Active (`7` read-only commands)

## Command Inventory

| Command | Status | Summary |
|---|---|---|
| [`ustaad system disk`](#ustaad-system-disk) | Active | Execute the `system.disk` command. |
| [`ustaad system doctor`](#ustaad-system-doctor) | Active | Execute the `system.doctor` command. |
| [`ustaad system info`](#ustaad-system-info) | Active | Execute the `system.info` command. |
| [`ustaad system memory`](#ustaad-system-memory) | Active | Execute the `system.memory` command. |
| [`ustaad system ports`](#ustaad-system-ports) | Active | Execute the `system.ports` command. |
| [`ustaad system processes`](#ustaad-system-processes) | Active | Execute the `system.processes` command. |
| [`ustaad system tools`](#ustaad-system-tools) | Active | Execute the `system.tools` command. |

## Toolkit Safety & Limitations

- Strictly read-only; never exposes process command lines or environment variables.
- Unavailable metrics (such as `frequency_mhz` on certain macOS environments) are reported as `null`.

## Command Reference

### `ustaad system disk`

- **Status:** Active
- **Purpose:** Execute the `system.disk` command.
- **Syntax:** `ustaad system disk [OPTIONS]`

#### Arguments & Options

```text
Usage: ustaad system disk [OPTIONS]

Options:
  --path <str>
  --low-threshold <float range>  [default: 10.0; 0<=x<=100]
  --format <str>                 [default: human]
  --help                         Show this message and exit.
```

#### Examples (Syntax-Verified)

```bash
ustaad system disk --help
ustaad system disk --format json
```

#### Output & Exit Behavior

Writes structured results to `stdout` (supporting `--format` where listed above) and diagnostics to `stderr`. See [Command Reference](../command-reference.md) for the shared exit-code contract (`0..6`, `130`).

### `ustaad system doctor`

- **Status:** Active
- **Purpose:** Execute the `system.doctor` command.
- **Syntax:** `ustaad system doctor [OPTIONS]`

#### Arguments & Options

```text
Usage: ustaad system doctor [OPTIONS]

Options:
  --ports
  --format <str>  [default: human]
  --help          Show this message and exit.
```

#### Examples (Syntax-Verified)

```bash
ustaad system doctor --help
ustaad system doctor --format json
```

#### Output & Exit Behavior

Writes structured results to `stdout` (supporting `--format` where listed above) and diagnostics to `stderr`. See [Command Reference](../command-reference.md) for the shared exit-code contract (`0..6`, `130`).

### `ustaad system info`

- **Status:** Active
- **Purpose:** Execute the `system.info` command.
- **Syntax:** `ustaad system info [OPTIONS]`

#### Arguments & Options

```text
Usage: ustaad system info [OPTIONS]

Options:
  --format <str>  [default: human]
  --help          Show this message and exit.
```

#### Examples (Syntax-Verified)

```bash
ustaad system info --help
ustaad system info --format json
```

#### Output & Exit Behavior

Writes structured results to `stdout` (supporting `--format` where listed above) and diagnostics to `stderr`. See [Command Reference](../command-reference.md) for the shared exit-code contract (`0..6`, `130`).

### `ustaad system memory`

- **Status:** Active
- **Purpose:** Execute the `system.memory` command.
- **Syntax:** `ustaad system memory [OPTIONS]`

#### Arguments & Options

```text
Usage: ustaad system memory [OPTIONS]

Options:
  --limit <int range>  [default: 10; x>=1]
  --format <str>       [default: human]
  --help               Show this message and exit.
```

#### Examples (Syntax-Verified)

```bash
ustaad system memory --help
ustaad system memory --format json
```

#### Output & Exit Behavior

Writes structured results to `stdout` (supporting `--format` where listed above) and diagnostics to `stderr`. See [Command Reference](../command-reference.md) for the shared exit-code contract (`0..6`, `130`).

### `ustaad system ports`

- **Status:** Active
- **Purpose:** Execute the `system.ports` command.
- **Syntax:** `ustaad system ports [OPTIONS]`

#### Arguments & Options

```text
Usage: ustaad system ports [OPTIONS]

Options:
  --port <int range>  [1<=x<=65535]
  --protocol <str>
  --format <str>      [default: human]
  --help              Show this message and exit.
```

#### Examples (Syntax-Verified)

```bash
ustaad system ports --help
ustaad system ports --format json
```

#### Output & Exit Behavior

Writes structured results to `stdout` (supporting `--format` where listed above) and diagnostics to `stderr`. See [Command Reference](../command-reference.md) for the shared exit-code contract (`0..6`, `130`).

### `ustaad system processes`

- **Status:** Active
- **Purpose:** Execute the `system.processes` command.
- **Syntax:** `ustaad system processes [OPTIONS]`

#### Arguments & Options

```text
Usage: ustaad system processes [OPTIONS]

Options:
  --name <str>
  --status <str>
  --sort <str>         [default: pid]
  --limit <int range>  [default: 50; x>=1]
  --format <str>       [default: human]
  --help               Show this message and exit.
```

#### Examples (Syntax-Verified)

```bash
ustaad system processes --help
ustaad system processes --format json
```

#### Output & Exit Behavior

Writes structured results to `stdout` (supporting `--format` where listed above) and diagnostics to `stderr`. See [Command Reference](../command-reference.md) for the shared exit-code contract (`0..6`, `130`).

### `ustaad system tools`

- **Status:** Active
- **Purpose:** Execute the `system.tools` command.
- **Syntax:** `ustaad system tools [OPTIONS]`

#### Arguments & Options

```text
Usage: ustaad system tools [OPTIONS]

Options:
  --tool <list[str]>
  --format <str>      [default: human]
  --help              Show this message and exit.
```

#### Examples (Syntax-Verified)

```bash
ustaad system tools --help
ustaad system tools --format json
```

#### Output & Exit Behavior

Writes structured results to `stdout` (supporting `--format` where listed above) and diagnostics to `stderr`. See [Command Reference](../command-reference.md) for the shared exit-code contract (`0..6`, `130`).

## Related Documentation

[Command Reference](../command-reference.md) · [Known Limitations](../known-limitations.md)
