# `env` Toolkit

**Purpose:** Static environment diagnostics.
**Availability:** Active (`5` read-only commands)

## Command Inventory

| Command | Status | Summary |
|---|---|---|
| [`ustaad env check`](#ustaad-env-check) | Active | Execute the `env.check` command. |
| [`ustaad env compare`](#ustaad-env-compare) | Active | Execute the `env.compare` command. |
| [`ustaad env dependencies`](#ustaad-env-dependencies) | Active | Execute the `env.dependencies` command. |
| [`ustaad env doctor`](#ustaad-env-doctor) | Active | Execute the `env.doctor` command. |
| [`ustaad env missing`](#ustaad-env-missing) | Active | Execute the `env.missing` command. |

## Toolkit Safety & Limitations

- Static, offline, and read-only; avoids exposing sensitive environment secrets.

## Command Reference

### `ustaad env check`

- **Status:** Active
- **Purpose:** Execute the `env.check` command.
- **Syntax:** `ustaad env check [OPTIONS] [target]`

#### Arguments & Options

```text
Usage: ustaad env check [OPTIONS] [target]

Arguments:
  target <str>  [default: .env]

Options:
  --format <str>  [default: human]
  --help          Show this message and exit.
```

#### Examples (Syntax-Verified)

```bash
ustaad env check --help
ustaad env check --format json
```

#### Output & Exit Behavior

Writes structured results to `stdout` (supporting `--format` where listed above) and diagnostics to `stderr`. See [Command Reference](../command-reference.md) for the shared exit-code contract (`0..6`, `130`).

### `ustaad env compare`

- **Status:** Active
- **Purpose:** Execute the `env.compare` command.
- **Syntax:** `ustaad env compare [OPTIONS] [target]`

#### Arguments & Options

```text
Usage: ustaad env compare [OPTIONS] [target]

Arguments:
  target <str>  [default: .env]

Options:
  --other <str>   [required]
  --format <str>  [default: human]
  --help          Show this message and exit.
```

#### Examples (Syntax-Verified)

```bash
ustaad env compare --help
ustaad env compare --format json
```

#### Output & Exit Behavior

Writes structured results to `stdout` (supporting `--format` where listed above) and diagnostics to `stderr`. See [Command Reference](../command-reference.md) for the shared exit-code contract (`0..6`, `130`).

### `ustaad env dependencies`

- **Status:** Active
- **Purpose:** Execute the `env.dependencies` command.
- **Syntax:** `ustaad env dependencies [OPTIONS] [target]`

#### Arguments & Options

```text
Usage: ustaad env dependencies [OPTIONS] [target]

Arguments:
  target <str>  [default: .]

Options:
  --probe <list[str]>
  --format <str>       [default: human]
  --help               Show this message and exit.
```

#### Examples (Syntax-Verified)

```bash
ustaad env dependencies --help
ustaad env dependencies --format json
```

#### Output & Exit Behavior

Writes structured results to `stdout` (supporting `--format` where listed above) and diagnostics to `stderr`. See [Command Reference](../command-reference.md) for the shared exit-code contract (`0..6`, `130`).

### `ustaad env doctor`

- **Status:** Active
- **Purpose:** Execute the `env.doctor` command.
- **Syntax:** `ustaad env doctor [OPTIONS] [target]`

#### Arguments & Options

```text
Usage: ustaad env doctor [OPTIONS] [target]

Arguments:
  target <str>  [default: .env]

Options:
  --format <str>  [default: human]
  --help          Show this message and exit.
```

#### Examples (Syntax-Verified)

```bash
ustaad env doctor --help
ustaad env doctor --format json
```

#### Output & Exit Behavior

Writes structured results to `stdout` (supporting `--format` where listed above) and diagnostics to `stderr`. See [Command Reference](../command-reference.md) for the shared exit-code contract (`0..6`, `130`).

### `ustaad env missing`

- **Status:** Active
- **Purpose:** Execute the `env.missing` command.
- **Syntax:** `ustaad env missing [OPTIONS] [target]`

#### Arguments & Options

```text
Usage: ustaad env missing [OPTIONS] [target]

Arguments:
  target <str>  [default: .env]

Options:
  --required <list[str]>
  --reference <str>
  --process-env
  --format <str>          [default: human]
  --help                  Show this message and exit.
```

#### Examples (Syntax-Verified)

```bash
ustaad env missing --help
ustaad env missing --format json
```

#### Output & Exit Behavior

Writes structured results to `stdout` (supporting `--format` where listed above) and diagnostics to `stderr`. See [Command Reference](../command-reference.md) for the shared exit-code contract (`0..6`, `130`).

## Related Documentation

[Command Reference](../command-reference.md) · [System Toolkit](system.md)
