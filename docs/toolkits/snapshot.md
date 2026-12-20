# `snapshot` Toolkit

**Purpose:** Bounded directory snapshots.
**Availability:** Active (`5` commands)

## Command Inventory

| Command | Status | Summary |
|---|---|---|
| [`ustaad snapshot compare`](#ustaad-snapshot-compare) | Active | Execute the `snapshot.compare` command. |
| [`ustaad snapshot create`](#ustaad-snapshot-create) | Active | Execute the `snapshot.create` command. |
| [`ustaad snapshot export`](#ustaad-snapshot-export) | Active | Execute the `snapshot.export` command. |
| [`ustaad snapshot inspect`](#ustaad-snapshot-inspect) | Active | Execute the `snapshot.inspect` command. |
| [`ustaad snapshot tree`](#ustaad-snapshot-tree) | Active | Execute the `snapshot.tree` command. |

## Toolkit Safety & Limitations

- Enforces resource budgets, link/junction protection, and non-overwriting exports.

## Command Reference

### `ustaad snapshot compare`

- **Status:** Active
- **Purpose:** Execute the `snapshot.compare` command.
- **Syntax:** `ustaad snapshot compare [OPTIONS] {target}`

#### Arguments & Options

```text
Usage: ustaad snapshot compare [OPTIONS] {target}

Arguments:
  target <str>  [required]

Options:
  --other <str>                 [required]
  --metadata / --no-metadata    [default: metadata]
  --checksums / --no-checksums  [default: checksums]
  --renames
  --format <str>                [default: human]
  --help                        Show this message and exit.
```

#### Examples (Syntax-Verified)

```bash
ustaad snapshot compare --help
ustaad snapshot compare --format json
```

#### Output & Exit Behavior

Writes structured results to `stdout` (supporting `--format` where listed above) and diagnostics to `stderr`. See [Command Reference](../command-reference.md) for the shared exit-code contract (`0..6`, `130`).

### `ustaad snapshot create`

- **Status:** Active
- **Purpose:** Execute the `snapshot.create` command.
- **Syntax:** `ustaad snapshot create [OPTIONS] [target]`

#### Arguments & Options

```text
Usage: ustaad snapshot create [OPTIONS] [target]

Arguments:
  target <str>  [default: .]

Options:
  -o, --output <str>     [required]
  --checksum
  --include <list[str]>
  --exclude <list[str]>
  --include-hidden
  --no-gitignore
  --depth <int range>    [x>=0]
  --preview
  --format <str>         [default: human]
  --help                 Show this message and exit.
```

#### Examples (Syntax-Verified)

```bash
ustaad snapshot create --help
ustaad snapshot create --format json
```

#### Output & Exit Behavior

Writes structured results to `stdout` (supporting `--format` where listed above) and diagnostics to `stderr`. See [Command Reference](../command-reference.md) for the shared exit-code contract (`0..6`, `130`).

### `ustaad snapshot export`

- **Status:** Active
- **Purpose:** Execute the `snapshot.export` command.
- **Syntax:** `ustaad snapshot export [OPTIONS] {target}`

#### Arguments & Options

```text
Usage: ustaad snapshot export [OPTIONS] {target}

Arguments:
  target <str>  [required]

Options:
  -o, --output <str>
  --export-format <str>  [default: json]
  --include <list[str]>
  --exclude <list[str]>
  --preview
  --format <str>         [default: human]
  --help                 Show this message and exit.
```

#### Examples (Syntax-Verified)

```bash
ustaad snapshot export --help
ustaad snapshot export --format json
```

#### Output & Exit Behavior

Writes structured results to `stdout` (supporting `--format` where listed above) and diagnostics to `stderr`. See [Command Reference](../command-reference.md) for the shared exit-code contract (`0..6`, `130`).

### `ustaad snapshot inspect`

- **Status:** Active
- **Purpose:** Execute the `snapshot.inspect` command.
- **Syntax:** `ustaad snapshot inspect [OPTIONS] {target}`

#### Arguments & Options

```text
Usage: ustaad snapshot inspect [OPTIONS] {target}

Arguments:
  target <str>  [required]

Options:
  --largest <int range>  [default: 10; x>=1]
  --format <str>         [default: human]
  --help                 Show this message and exit.
```

#### Examples (Syntax-Verified)

```bash
ustaad snapshot inspect --help
ustaad snapshot inspect --format json
```

#### Output & Exit Behavior

Writes structured results to `stdout` (supporting `--format` where listed above) and diagnostics to `stderr`. See [Command Reference](../command-reference.md) for the shared exit-code contract (`0..6`, `130`).

### `ustaad snapshot tree`

- **Status:** Active
- **Purpose:** Execute the `snapshot.tree` command.
- **Syntax:** `ustaad snapshot tree [OPTIONS] {target}`

#### Arguments & Options

```text
Usage: ustaad snapshot tree [OPTIONS] {target}

Arguments:
  target <str>  [required]

Options:
  --depth <int range>    [x>=0]
  --include <list[str]>
  --exclude <list[str]>
  --sort <str>           [default: path]
  --sizes
  --format <str>         [default: human]
  --help                 Show this message and exit.
```

#### Examples (Syntax-Verified)

```bash
ustaad snapshot tree --help
ustaad snapshot tree --format json
```

#### Output & Exit Behavior

Writes structured results to `stdout` (supporting `--format` where listed above) and diagnostics to `stderr`. See [Command Reference](../command-reference.md) for the shared exit-code contract (`0..6`, `130`).

## Related Documentation

[Command Reference](../command-reference.md) · [Files Toolkit](files.md)
