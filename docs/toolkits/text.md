# `text` Toolkit

**Purpose:** Text processing utilities.
**Availability:** Active (`7` commands)

## Command Inventory

| Command | Status | Summary |
|---|---|---|
| [`ustaad text dedupe`](#ustaad-text-dedupe) | Active | Remove duplicate lines into a new output file. |
| [`ustaad text diff`](#ustaad-text-diff) | Active | Compare two text files and display a unified diff. |
| [`ustaad text encoding`](#ustaad-text-encoding) | Active | Inspect text encoding or convert between supported encodings. |
| [`ustaad text normalize`](#ustaad-text-normalize) | Active | Normalize line endings, trailing whitespace, and blank lines. |
| [`ustaad text replace`](#ustaad-text-replace) | Active | Replace literal text into a new output file. |
| [`ustaad text search`](#ustaad-text-search) | Active | Search for literal text within a file. |
| [`ustaad text stats`](#ustaad-text-stats) | Active | Display line, word, character, and line-ending statistics. |

## Toolkit Safety & Limitations

- Offline and non-overwriting; file-writing commands refuse existing `--output` paths and support `--dry-run`.

## Command Reference

### `ustaad text dedupe`

- **Status:** Active
- **Purpose:** Remove duplicate lines into a new output file.
- **Syntax:** `ustaad text dedupe [OPTIONS] {INPUT}`

#### Arguments & Options

```text
Usage: ustaad text dedupe [OPTIONS] {INPUT}

  Remove duplicate lines into a new output file.

Arguments:
  INPUT <str>  Required source text file.  [required]

Options:
  -o, --output OUTPUT  Required destination file (must not already exist).
                       [required]
  --ignore-case        Compare lines case-insensitively.
  --dry-run            Preview without creating or modifying files.
  --help               Show this message and exit.
```

#### Examples (Syntax-Verified)

```bash
ustaad text dedupe --help
ustaad text dedupe input.txt --output output.txt --dry-run
```

#### Output & Exit Behavior

Writes structured results to `stdout` (supporting `--format` where listed above) and diagnostics to `stderr`. See [Command Reference](../command-reference.md) for the shared exit-code contract (`0..6`, `130`).

### `ustaad text diff`

- **Status:** Active
- **Purpose:** Compare two text files and display a unified diff.
- **Syntax:** `ustaad text diff [OPTIONS] {LEFT} {RIGHT}`

#### Arguments & Options

```text
Usage: ustaad text diff [OPTIONS] {LEFT} {RIGHT}

  Compare two text files and display a unified diff.

Arguments:
  LEFT <str>   First text file to compare.  [required]
  RIGHT <str>  Second text file to compare.  [required]

Options:
  --context <int>        Number of context lines around differences.  [default:
                         3]
  --ignore-whitespace    Ignore inline whitespace and line-ending differences.
  --format [human|json]  Output format: human or json.  [default: human]
  --help                 Show this message and exit.
```

#### Examples (Syntax-Verified)

```bash
ustaad text diff --help
ustaad text diff --format json
```

#### Output & Exit Behavior

Writes structured results to `stdout` (supporting `--format` where listed above) and diagnostics to `stderr`. See [Command Reference](../command-reference.md) for the shared exit-code contract (`0..6`, `130`).

### `ustaad text encoding`

- **Status:** Active
- **Purpose:** Inspect text encoding or convert between supported encodings.
- **Syntax:** `ustaad text encoding [OPTIONS] {INPUT}`

#### Arguments & Options

```text
Usage: ustaad text encoding [OPTIONS] {INPUT}

  Inspect text encoding or convert between supported encodings.

Arguments:
  INPUT <str>  Required source text file.  [required]

Options:
  --from <str>           Source encoding (utf-8, utf-8-bom, utf-16-le,
                         utf-16-be, latin-1).
  --to <str>             Target encoding (utf-8, utf-8-bom, utf-16-le,
                         utf-16-be, latin-1).
  -o, --output OUTPUT    Destination file for encoding conversion.
  --dry-run              Preview conversion without creating or modifying files.
  --format [human|json]  Output format: human or json.  [default: human]
  --help                 Show this message and exit.
```

#### Examples (Syntax-Verified)

```bash
ustaad text encoding --help
ustaad text encoding input.txt --output output.txt --dry-run
```

#### Output & Exit Behavior

Writes structured results to `stdout` (supporting `--format` where listed above) and diagnostics to `stderr`. See [Command Reference](../command-reference.md) for the shared exit-code contract (`0..6`, `130`).

### `ustaad text normalize`

- **Status:** Active
- **Purpose:** Normalize line endings, trailing whitespace, and blank lines.
- **Syntax:** `ustaad text normalize [OPTIONS] {INPUT}`

#### Arguments & Options

```text
Usage: ustaad text normalize [OPTIONS] {INPUT}

  Normalize line endings, trailing whitespace, and blank lines.

Arguments:
  INPUT <str>  Required source text file.  [required]

Options:
  -o, --output OUTPUT             Required destination file (must not already
                                  exist).  [required]
  --remove-blank-lines            Remove empty and whitespace-only lines.
  --trim-trailing-whitespace      Remove trailing spaces and tabs.
  --line-ending [preserve|lf|crlf]
                                  Line ending mode: preserve, lf, or crlf.
                                  [default: preserve]
  --dry-run                       Preview without creating or modifying files.
  --help                          Show this message and exit.
```

#### Examples (Syntax-Verified)

```bash
ustaad text normalize --help
ustaad text normalize input.txt --output output.txt --dry-run
```

#### Output & Exit Behavior

Writes structured results to `stdout` (supporting `--format` where listed above) and diagnostics to `stderr`. See [Command Reference](../command-reference.md) for the shared exit-code contract (`0..6`, `130`).

### `ustaad text replace`

- **Status:** Active
- **Purpose:** Replace literal text into a new output file.
- **Syntax:** `ustaad text replace [OPTIONS] {INPUT}`

#### Arguments & Options

```text
Usage: ustaad text replace [OPTIONS] {INPUT}

  Replace literal text into a new output file.

Arguments:
  INPUT <str>  Required source text file.  [required]

Options:
  --find <str>         Required literal text to find.  [required]
  --replace <str>      Literal replacement text (may be empty).  [required]
  -o, --output OUTPUT  Required destination file (must not already exist).
                       [required]
  --ignore-case        Perform case-insensitive matching.
  --dry-run            Preview without creating or modifying files.
  --help               Show this message and exit.
```

#### Examples (Syntax-Verified)

```bash
ustaad text replace --help
ustaad text replace input.txt --output output.txt --dry-run
```

#### Output & Exit Behavior

Writes structured results to `stdout` (supporting `--format` where listed above) and diagnostics to `stderr`. See [Command Reference](../command-reference.md) for the shared exit-code contract (`0..6`, `130`).

### `ustaad text search`

- **Status:** Active
- **Purpose:** Search for literal text within a file.
- **Syntax:** `ustaad text search [OPTIONS] {INPUT}`

#### Arguments & Options

```text
Usage: ustaad text search [OPTIONS] {INPUT}

  Search for literal text within a file.

Arguments:
  INPUT <str>  Required source text file.  [required]

Options:
  --query <str>          Required literal search text.  [required]
  --ignore-case          Perform case-insensitive search.
  --count                Display matching line and occurrence counts only.
  --format [human|json]  Output format: human or json.  [default: human]
  --help                 Show this message and exit.
```

#### Examples (Syntax-Verified)

```bash
ustaad text search --help
ustaad text search --format json
```

#### Output & Exit Behavior

Writes structured results to `stdout` (supporting `--format` where listed above) and diagnostics to `stderr`. See [Command Reference](../command-reference.md) for the shared exit-code contract (`0..6`, `130`).

### `ustaad text stats`

- **Status:** Active
- **Purpose:** Display line, word, character, and line-ending statistics.
- **Syntax:** `ustaad text stats [OPTIONS] {INPUT}`

#### Arguments & Options

```text
Usage: ustaad text stats [OPTIONS] {INPUT}

  Display line, word, character, and line-ending statistics.

Arguments:
  INPUT <str>  Required source text file.  [required]

Options:
  --format [human|json]  Output format: human or json.  [default: human]
  --help                 Show this message and exit.
```

#### Examples (Syntax-Verified)

```bash
ustaad text stats --help
ustaad text stats --format json
```

#### Output & Exit Behavior

Writes structured results to `stdout` (supporting `--format` where listed above) and diagnostics to `stderr`. See [Command Reference](../command-reference.md) for the shared exit-code contract (`0..6`, `130`).

## Related Documentation

[Command Reference](../command-reference.md) · [Quick Start](../quick-start.md)
