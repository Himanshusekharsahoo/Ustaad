# `json` Toolkit

**Purpose:** JSON utilities.
**Availability:** Active (`6` commands)

## Command Inventory

| Command | Status | Summary |
|---|---|---|
| [`ustaad json diff`](#ustaad-json-diff) | Active | Compare two JSON documents structurally and read-only. |
| [`ustaad json format`](#ustaad-json-format) | Active | Pretty-print a JSON file safely into a new output file. |
| [`ustaad json minify`](#ustaad-json-minify) | Active | Minify JSON by removing unnecessary whitespace safely into a new file. |
| [`ustaad json query`](#ustaad-json-query) | Active | Extract values from JSON using dotted and bracket query paths. |
| [`ustaad json stats`](#ustaad-json-stats) | Active | Analyze JSON nodes, nesting depth, and value-type statistics read-only. |
| [`ustaad json validate`](#ustaad-json-validate) | Active | Validate JSON syntax and strict duplicate-key rules read-only. |

## Toolkit Safety & Limitations

- `format` and `minify` refuse to overwrite existing `--output` destinations and support `--dry-run`.
- Enforces strict duplicate-key validation and bounded nesting depth.

## Command Reference

### `ustaad json diff`

- **Status:** Active
- **Purpose:** Compare two JSON documents structurally and read-only.
- **Syntax:** `ustaad json diff [OPTIONS] {OLD_JSON} {NEW_JSON}`

#### Arguments & Options

```text
Usage: ustaad json diff [OPTIONS] {OLD_JSON} {NEW_JSON}

  Compare two JSON documents structurally and read-only.

Arguments:
  OLD_JSON <str>  First JSON file to compare.  [required]
  NEW_JSON <str>  Second JSON file to compare.  [required]

Options:
  --unordered-arrays           Compare arrays using multiset element semantics
                               instead of order.
  --format [plain|human|json]  Result output format: plain, human, or json.
                               [default: human]
  --help                       Show this message and exit.
```

#### Examples (Syntax-Verified)

```bash
ustaad json diff --help
ustaad json diff --format json
```

#### Output & Exit Behavior

Writes structured results to `stdout` (supporting `--format` where listed above) and diagnostics to `stderr`. See [Command Reference](../command-reference.md) for the shared exit-code contract (`0..6`, `130`).

### `ustaad json format`

- **Status:** Active
- **Purpose:** Pretty-print a JSON file safely into a new output file.
- **Syntax:** `ustaad json format [OPTIONS] {INPUT}`

#### Arguments & Options

```text
Usage: ustaad json format [OPTIONS] {INPUT}

  Pretty-print a JSON file safely into a new output file.

Arguments:
  INPUT <str>  Required source JSON file.  [required]

Options:
  -o, --output OUTPUT          Required destination file (must not already
                               exist).  [required]
  --indent <int>               Indentation width in spaces (1-8).  [default: 2]
  --sort-keys                  Sort object members lexicographically by key.
  --ensure-ascii               Escape non-ASCII characters using \uXXXX
                               sequences.
  --dry-run                    Preview without creating or modifying files.
  --format [plain|human|json]  Result output format: plain, human, or json.
                               [default: human]
  --help                       Show this message and exit.
```

#### Examples (Syntax-Verified)

```bash
ustaad json format --help
ustaad json format input.txt --output output.txt --dry-run
```

#### Output & Exit Behavior

Writes structured results to `stdout` (supporting `--format` where listed above) and diagnostics to `stderr`. See [Command Reference](../command-reference.md) for the shared exit-code contract (`0..6`, `130`).

### `ustaad json minify`

- **Status:** Active
- **Purpose:** Minify JSON by removing unnecessary whitespace safely into a new file.
- **Syntax:** `ustaad json minify [OPTIONS] {INPUT}`

#### Arguments & Options

```text
Usage: ustaad json minify [OPTIONS] {INPUT}

  Minify JSON by removing unnecessary whitespace safely into a new file.

Arguments:
  INPUT <str>  Required source JSON file.  [required]

Options:
  -o, --output OUTPUT          Required destination file (must not already
                               exist).  [required]
  --sort-keys                  Sort object members lexicographically by key.
  --ensure-ascii               Escape non-ASCII characters using \uXXXX
                               sequences.
  --dry-run                    Preview without creating or modifying files.
  --format [plain|human|json]  Result output format: plain, human, or json.
                               [default: human]
  --help                       Show this message and exit.
```

#### Examples (Syntax-Verified)

```bash
ustaad json minify --help
ustaad json minify input.txt --output output.txt --dry-run
```

#### Output & Exit Behavior

Writes structured results to `stdout` (supporting `--format` where listed above) and diagnostics to `stderr`. See [Command Reference](../command-reference.md) for the shared exit-code contract (`0..6`, `130`).

### `ustaad json query`

- **Status:** Active
- **Purpose:** Extract values from JSON using dotted and bracket query paths.
- **Syntax:** `ustaad json query [OPTIONS] {INPUT} {QUERY_PATH}`

#### Arguments & Options

```text
Usage: ustaad json query [OPTIONS] {INPUT} {QUERY_PATH}

  Extract values from JSON using dotted and bracket query paths.

Arguments:
  INPUT <str>       Required source JSON file.  [required]
  QUERY_PATH <str>  Query path (e.g. $, users[0].name, ["app.version"]).
                    [required]

Options:
  --format [plain|human|json]  Result output format: plain, human, or json.
                               [default: human]
  --help                       Show this message and exit.
```

#### Examples (Syntax-Verified)

```bash
ustaad json query --help
ustaad json query --format json
```

#### Output & Exit Behavior

Writes structured results to `stdout` (supporting `--format` where listed above) and diagnostics to `stderr`. See [Command Reference](../command-reference.md) for the shared exit-code contract (`0..6`, `130`).

### `ustaad json stats`

- **Status:** Active
- **Purpose:** Analyze JSON nodes, nesting depth, and value-type statistics read-only.
- **Syntax:** `ustaad json stats [OPTIONS] {INPUT}`

#### Arguments & Options

```text
Usage: ustaad json stats [OPTIONS] {INPUT}

  Analyze JSON nodes, nesting depth, and value-type statistics read-only.

Arguments:
  INPUT <str>  Required source JSON file.  [required]

Options:
  --format [plain|human|json]  Result output format: plain, human, or json.
                               [default: human]
  --help                       Show this message and exit.
```

#### Examples (Syntax-Verified)

```bash
ustaad json stats --help
ustaad json stats --format json
```

#### Output & Exit Behavior

Writes structured results to `stdout` (supporting `--format` where listed above) and diagnostics to `stderr`. See [Command Reference](../command-reference.md) for the shared exit-code contract (`0..6`, `130`).

### `ustaad json validate`

- **Status:** Active
- **Purpose:** Validate JSON syntax and strict duplicate-key rules read-only.
- **Syntax:** `ustaad json validate [OPTIONS] {INPUT}`

#### Arguments & Options

```text
Usage: ustaad json validate [OPTIONS] {INPUT}

  Validate JSON syntax and strict duplicate-key rules read-only.

Arguments:
  INPUT <str>  Required source JSON file.  [required]

Options:
  --format [plain|human|json]  Result output format: plain, human, or json.
                               [default: human]
  --help                       Show this message and exit.
```

#### Examples (Syntax-Verified)

```bash
ustaad json validate --help
ustaad json validate --format json
```

#### Output & Exit Behavior

Writes structured results to `stdout` (supporting `--format` where listed above) and diagnostics to `stderr`. See [Command Reference](../command-reference.md) for the shared exit-code contract (`0..6`, `130`).

## Related Documentation

[Command Reference](../command-reference.md) · [Quick Start](../quick-start.md)
