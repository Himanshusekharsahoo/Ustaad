# `csv` Toolkit

**Purpose:** Safe CSV analysis and transformation.
**Availability:** Active (`8` commands)

## Command Inventory

| Command | Status | Summary |
|---|---|---|
| [`ustaad csv convert`](#ustaad-csv-convert) | Active | Execute the `csv.convert` command. |
| [`ustaad csv dedupe`](#ustaad-csv-dedupe) | Active | Execute the `csv.dedupe` command. |
| [`ustaad csv filter`](#ustaad-csv-filter) | Active | Execute the `csv.filter` command. |
| [`ustaad csv inspect`](#ustaad-csv-inspect) | Active | Execute the `csv.inspect` command. |
| [`ustaad csv merge`](#ustaad-csv-merge) | Active | Execute the `csv.merge` command. |
| [`ustaad csv sort`](#ustaad-csv-sort) | Active | Execute the `csv.sort` command. |
| [`ustaad csv stats`](#ustaad-csv-stats) | Active | Execute the `csv.stats` command. |
| [`ustaad csv validate`](#ustaad-csv-validate) | Active | Execute the `csv.validate` command. |

## Toolkit Safety & Limitations

- Offline and non-overwriting; transformation commands require a non-existing `--output` path.
- Enforces bounded file size and row limits.

## Command Reference

### `ustaad csv convert`

- **Status:** Active
- **Purpose:** Execute the `csv.convert` command.
- **Syntax:** `ustaad csv convert [OPTIONS] {target}`

#### Arguments & Options

```text
Usage: ustaad csv convert [OPTIONS] {target}

Arguments:
  target <str>  [required]

Options:
  --to <str>          [default: json]
  --from <str>        [default: csv]
  -o, --output <str>
  --preview
  --reject-formulas
  --format <str>      [default: human]
  --help              Show this message and exit.
```

#### Examples (Syntax-Verified)

```bash
ustaad csv convert --help
ustaad csv convert --format json
```

#### Output & Exit Behavior

Writes structured results to `stdout` (supporting `--format` where listed above) and diagnostics to `stderr`. See [Command Reference](../command-reference.md) for the shared exit-code contract (`0..6`, `130`).

### `ustaad csv dedupe`

- **Status:** Active
- **Purpose:** Execute the `csv.dedupe` command.
- **Syntax:** `ustaad csv dedupe [OPTIONS] {target}`

#### Arguments & Options

```text
Usage: ustaad csv dedupe [OPTIONS] {target}

Arguments:
  target <str>  [required]

Options:
  --column <list[str]>
  --keep <str>          [default: first]
  -o, --output <str>
  --preview
  --format <str>        [default: human]
  --help                Show this message and exit.
```

#### Examples (Syntax-Verified)

```bash
ustaad csv dedupe --help
ustaad csv dedupe --format json
```

#### Output & Exit Behavior

Writes structured results to `stdout` (supporting `--format` where listed above) and diagnostics to `stderr`. See [Command Reference](../command-reference.md) for the shared exit-code contract (`0..6`, `130`).

### `ustaad csv filter`

- **Status:** Active
- **Purpose:** Execute the `csv.filter` command.
- **Syntax:** `ustaad csv filter [OPTIONS] {target}`

#### Arguments & Options

```text
Usage: ustaad csv filter [OPTIONS] {target}

Arguments:
  target <str>  [required]

Options:
  --where <list[str]>
  --mode <str>          [default: and]
  --column <list[str]>
  -o, --output <str>
  --preview
  --reject-formulas
  --format <str>        [default: human]
  --help                Show this message and exit.
```

#### Examples (Syntax-Verified)

```bash
ustaad csv filter --help
ustaad csv filter --format json
```

#### Output & Exit Behavior

Writes structured results to `stdout` (supporting `--format` where listed above) and diagnostics to `stderr`. See [Command Reference](../command-reference.md) for the shared exit-code contract (`0..6`, `130`).

### `ustaad csv inspect`

- **Status:** Active
- **Purpose:** Execute the `csv.inspect` command.
- **Syntax:** `ustaad csv inspect [OPTIONS] {target}`

#### Arguments & Options

```text
Usage: ustaad csv inspect [OPTIONS] {target}

Arguments:
  target <str>  [required]

Options:
  --sample <int range>    [default: 5; x>=0]
  --delimiter <str>
  --header / --no-header
  --format <str>          [default: human]
  --help                  Show this message and exit.
```

#### Examples (Syntax-Verified)

```bash
ustaad csv inspect --help
ustaad csv inspect --format json
```

#### Output & Exit Behavior

Writes structured results to `stdout` (supporting `--format` where listed above) and diagnostics to `stderr`. See [Command Reference](../command-reference.md) for the shared exit-code contract (`0..6`, `130`).

### `ustaad csv merge`

- **Status:** Active
- **Purpose:** Execute the `csv.merge` command.
- **Syntax:** `ustaad csv merge [OPTIONS] {inputs}...`

#### Arguments & Options

```text
Usage: ustaad csv merge [OPTIONS] {inputs}...

Arguments:
  inputs... <list[str]>  [required]

Options:
  --mode <str>           [default: strict]
  --allow-missing
  --source-column <str>
  -o, --output <str>     [required]
  --preview
  --format <str>         [default: human]
  --help                 Show this message and exit.
```

#### Examples (Syntax-Verified)

```bash
ustaad csv merge --help
ustaad csv merge --format json
```

#### Output & Exit Behavior

Writes structured results to `stdout` (supporting `--format` where listed above) and diagnostics to `stderr`. See [Command Reference](../command-reference.md) for the shared exit-code contract (`0..6`, `130`).

### `ustaad csv sort`

- **Status:** Active
- **Purpose:** Execute the `csv.sort` command.
- **Syntax:** `ustaad csv sort [OPTIONS] {target}`

#### Arguments & Options

```text
Usage: ustaad csv sort [OPTIONS] {target}

Arguments:
  target <str>  [required]

Options:
  --by <list[str]>
  --empty <str>       [default: last]
  -o, --output <str>
  --preview
  --format <str>      [default: human]
  --help              Show this message and exit.
```

#### Examples (Syntax-Verified)

```bash
ustaad csv sort --help
ustaad csv sort --format json
```

#### Output & Exit Behavior

Writes structured results to `stdout` (supporting `--format` where listed above) and diagnostics to `stderr`. See [Command Reference](../command-reference.md) for the shared exit-code contract (`0..6`, `130`).

### `ustaad csv stats`

- **Status:** Active
- **Purpose:** Execute the `csv.stats` command.
- **Syntax:** `ustaad csv stats [OPTIONS] {target}`

#### Arguments & Options

```text
Usage: ustaad csv stats [OPTIONS] {target}

Arguments:
  target <str>  [required]

Options:
  --delimiter <str>
  --header / --no-header
  --format <str>          [default: human]
  --help                  Show this message and exit.
```

#### Examples (Syntax-Verified)

```bash
ustaad csv stats --help
ustaad csv stats --format json
```

#### Output & Exit Behavior

Writes structured results to `stdout` (supporting `--format` where listed above) and diagnostics to `stderr`. See [Command Reference](../command-reference.md) for the shared exit-code contract (`0..6`, `130`).

### `ustaad csv validate`

- **Status:** Active
- **Purpose:** Execute the `csv.validate` command.
- **Syntax:** `ustaad csv validate [OPTIONS] {target}`

#### Arguments & Options

```text
Usage: ustaad csv validate [OPTIONS] {target}

Arguments:
  target <str>  [required]

Options:
  --required <list[str]>
  --type <list[str]>
  --delimiter <str>
  --header / --no-header
  --format <str>          [default: human]
  --help                  Show this message and exit.
```

#### Examples (Syntax-Verified)

```bash
ustaad csv validate --help
ustaad csv validate --format json
```

#### Output & Exit Behavior

Writes structured results to `stdout` (supporting `--format` where listed above) and diagnostics to `stderr`. See [Command Reference](../command-reference.md) for the shared exit-code contract (`0..6`, `130`).

## Related Documentation

[Command Reference](../command-reference.md) · [Quick Start](../quick-start.md)
