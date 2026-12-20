# `deps` Toolkit

**Purpose:** Offline dependency analysis.
**Availability:** Active (`6` offline commands)

## Command Inventory

| Command | Status | Summary |
|---|---|---|
| [`ustaad deps compare`](#ustaad-deps-compare) | Active | Execute the `deps.compare` command. |
| [`ustaad deps conflicts`](#ustaad-deps-conflicts) | Active | Execute the `deps.conflicts` command. |
| [`ustaad deps licenses`](#ustaad-deps-licenses) | Active | Execute the `deps.licenses` command. |
| [`ustaad deps outdated`](#ustaad-deps-outdated) | Active | Execute the `deps.outdated` command. |
| [`ustaad deps tree`](#ustaad-deps-tree) | Active | Execute the `deps.tree` command. |
| [`ustaad deps unused`](#ustaad-deps-unused) | Active | Execute the `deps.unused` command. |

## Toolkit Safety & Limitations

- Runs offline using local manifests, lockfiles, and installed package metadata without querying remote registries.

## Command Reference

### `ustaad deps compare`

- **Status:** Active
- **Purpose:** Execute the `deps.compare` command.
- **Syntax:** `ustaad deps compare [OPTIONS] [target]`

#### Arguments & Options

```text
Usage: ustaad deps compare [OPTIONS] [target]

Arguments:
  target <str>  [default: .]

Options:
  --other <str>                [required]
  --format [plain|human|json]  [default: human]
  --help                       Show this message and exit.
```

#### Examples (Syntax-Verified)

```bash
ustaad deps compare --help
ustaad deps compare --format json
```

#### Output & Exit Behavior

Writes structured results to `stdout` (supporting `--format` where listed above) and diagnostics to `stderr`. See [Command Reference](../command-reference.md) for the shared exit-code contract (`0..6`, `130`).

### `ustaad deps conflicts`

- **Status:** Active
- **Purpose:** Execute the `deps.conflicts` command.
- **Syntax:** `ustaad deps conflicts [OPTIONS] [target]`

#### Arguments & Options

```text
Usage: ustaad deps conflicts [OPTIONS] [target]

Arguments:
  target <str>  [default: .]

Options:
  --format [plain|human|json]  [default: human]
  --help                       Show this message and exit.
```

#### Examples (Syntax-Verified)

```bash
ustaad deps conflicts --help
ustaad deps conflicts --format json
```

#### Output & Exit Behavior

Writes structured results to `stdout` (supporting `--format` where listed above) and diagnostics to `stderr`. See [Command Reference](../command-reference.md) for the shared exit-code contract (`0..6`, `130`).

### `ustaad deps licenses`

- **Status:** Active
- **Purpose:** Execute the `deps.licenses` command.
- **Syntax:** `ustaad deps licenses [OPTIONS] [target]`

#### Arguments & Options

```text
Usage: ustaad deps licenses [OPTIONS] [target]

Arguments:
  target <str>  [default: .]

Options:
  --format [plain|human|json]  [default: human]
  --help                       Show this message and exit.
```

#### Examples (Syntax-Verified)

```bash
ustaad deps licenses --help
ustaad deps licenses --format json
```

#### Output & Exit Behavior

Writes structured results to `stdout` (supporting `--format` where listed above) and diagnostics to `stderr`. See [Command Reference](../command-reference.md) for the shared exit-code contract (`0..6`, `130`).

### `ustaad deps outdated`

- **Status:** Active
- **Purpose:** Execute the `deps.outdated` command.
- **Syntax:** `ustaad deps outdated [OPTIONS] [target]`

#### Arguments & Options

```text
Usage: ustaad deps outdated [OPTIONS] [target]

Arguments:
  target <str>  [default: .]

Options:
  --format [plain|human|json]  [default: human]
  --help                       Show this message and exit.
```

#### Examples (Syntax-Verified)

```bash
ustaad deps outdated --help
ustaad deps outdated --format json
```

#### Output & Exit Behavior

Writes structured results to `stdout` (supporting `--format` where listed above) and diagnostics to `stderr`. See [Command Reference](../command-reference.md) for the shared exit-code contract (`0..6`, `130`).

### `ustaad deps tree`

- **Status:** Active
- **Purpose:** Execute the `deps.tree` command.
- **Syntax:** `ustaad deps tree [OPTIONS] [target]`

#### Arguments & Options

```text
Usage: ustaad deps tree [OPTIONS] [target]

Arguments:
  target <str>  [default: .]

Options:
  --depth <int range>          [default: 3; x>=0]
  --include-development
  --format [plain|human|json]  [default: human]
  --help                       Show this message and exit.
```

#### Examples (Syntax-Verified)

```bash
ustaad deps tree --help
ustaad deps tree --format json
```

#### Output & Exit Behavior

Writes structured results to `stdout` (supporting `--format` where listed above) and diagnostics to `stderr`. See [Command Reference](../command-reference.md) for the shared exit-code contract (`0..6`, `130`).

### `ustaad deps unused`

- **Status:** Active
- **Purpose:** Execute the `deps.unused` command.
- **Syntax:** `ustaad deps unused [OPTIONS] [target]`

#### Arguments & Options

```text
Usage: ustaad deps unused [OPTIONS] [target]

Arguments:
  target <str>  [default: .]

Options:
  --format [plain|human|json]  [default: human]
  --help                       Show this message and exit.
```

#### Examples (Syntax-Verified)

```bash
ustaad deps unused --help
ustaad deps unused --format json
```

#### Output & Exit Behavior

Writes structured results to `stdout` (supporting `--format` where listed above) and diagnostics to `stderr`. See [Command Reference](../command-reference.md) for the shared exit-code contract (`0..6`, `130`).

## Related Documentation

[Command Reference](../command-reference.md) · [Project Toolkit](project.md)
