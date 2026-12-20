# `md` Toolkit

**Purpose:** Markdown utilities.
**Availability:** Active (`5` commands)

## Command Inventory

| Command | Status | Summary |
|---|---|---|
| [`ustaad md check`](#ustaad-md-check) | Active | Validate Markdown structural and formatting rules read-only. |
| [`ustaad md clean`](#ustaad-md-clean) | Active | Clean trailing whitespace, excessive blank lines, and line endings safely. |
| [`ustaad md links`](#ustaad-md-links) | Active | Extract, classify, and optionally check local links in Markdown. |
| [`ustaad md stats`](#ustaad-md-stats) | Active | Report Markdown document, structural, and prose reading statistics. |
| [`ustaad md toc`](#ustaad-md-toc) | Active | Generate a Markdown table of contents and optionally export it. |

## Toolkit Safety & Limitations

- Offline only; `md links` inspects local links without external HTTP requests.
- `md clean` and `md toc` refuse to overwrite existing output destinations.

## Command Reference

### `ustaad md check`

- **Status:** Active
- **Purpose:** Validate Markdown structural and formatting rules read-only.
- **Syntax:** `ustaad md check [OPTIONS] {INPUT}`

#### Arguments & Options

```text
Usage: ustaad md check [OPTIONS] {INPUT}

  Validate Markdown structural and formatting rules read-only.

Arguments:
  INPUT <str>  Required source Markdown file.  [required]

Options:
  --strict                     Treat warning-severity findings as validation
                               failures.
  --format [plain|human|json]  Output format: plain, human, or json.  [default:
                               human]
  --help                       Show this message and exit.
```

#### Examples (Syntax-Verified)

```bash
ustaad md check --help
ustaad md check --format json
```

#### Output & Exit Behavior

Writes structured results to `stdout` (supporting `--format` where listed above) and diagnostics to `stderr`. See [Command Reference](../command-reference.md) for the shared exit-code contract (`0..6`, `130`).

### `ustaad md clean`

- **Status:** Active
- **Purpose:** Clean trailing whitespace, excessive blank lines, and line endings safely.
- **Syntax:** `ustaad md clean [OPTIONS] {INPUT}`

#### Arguments & Options

```text
Usage: ustaad md clean [OPTIONS] {INPUT}

  Clean trailing whitespace, excessive blank lines, and line endings safely.

Arguments:
  INPUT <str>  Required source Markdown file.  [required]

Options:
  -o, --output OUTPUT             Required destination file (must not already
                                  exist).  [required]
  --trim-trailing-whitespace      Remove unnecessary trailing whitespace while
                                  keeping hard line breaks.
  --collapse-blank-lines          Collapse consecutive blank lines outside
                                  protected contexts.
  --line-ending [preserve|lf|crlf]
                                  Line ending mode: preserve, lf, or crlf.
                                  [default: preserve]
  --dry-run                       Preview without creating or modifying files.
  --help                          Show this message and exit.
```

#### Examples (Syntax-Verified)

```bash
ustaad md clean --help
ustaad md clean input.txt --output output.txt --dry-run
```

#### Output & Exit Behavior

Writes structured results to `stdout` (supporting `--format` where listed above) and diagnostics to `stderr`. See [Command Reference](../command-reference.md) for the shared exit-code contract (`0..6`, `130`).

### `ustaad md links`

- **Status:** Active
- **Purpose:** Extract, classify, and optionally check local links in Markdown.
- **Syntax:** `ustaad md links [OPTIONS] {INPUT}`

#### Arguments & Options

```text
Usage: ustaad md links [OPTIONS] {INPUT}

  Extract, classify, and optionally check local links in Markdown.

Arguments:
  INPUT <str>  Required source Markdown file.  [required]

Options:
  --type [all|external|internal|anchor|image]
                                  Filter links by type: all, external, internal,
                                  anchor, or image.  [default: all]
  --check-local                   Verify local relative targets and document
                                  anchors offline.
  --format [plain|human|json]     Output format: plain, human, or json.
                                  [default: human]
  --help                          Show this message and exit.
```

#### Examples (Syntax-Verified)

```bash
ustaad md links --help
ustaad md links --format json
```

#### Output & Exit Behavior

Writes structured results to `stdout` (supporting `--format` where listed above) and diagnostics to `stderr`. See [Command Reference](../command-reference.md) for the shared exit-code contract (`0..6`, `130`).

### `ustaad md stats`

- **Status:** Active
- **Purpose:** Report Markdown document, structural, and prose reading statistics.
- **Syntax:** `ustaad md stats [OPTIONS] {INPUT}`

#### Arguments & Options

```text
Usage: ustaad md stats [OPTIONS] {INPUT}

  Report Markdown document, structural, and prose reading statistics.

Arguments:
  INPUT <str>  Required source Markdown file.  [required]

Options:
  --format [plain|human|json]  Output format: plain, human, or json.  [default:
                               human]
  --help                       Show this message and exit.
```

#### Examples (Syntax-Verified)

```bash
ustaad md stats --help
ustaad md stats --format json
```

#### Output & Exit Behavior

Writes structured results to `stdout` (supporting `--format` where listed above) and diagnostics to `stderr`. See [Command Reference](../command-reference.md) for the shared exit-code contract (`0..6`, `130`).

### `ustaad md toc`

- **Status:** Active
- **Purpose:** Generate a Markdown table of contents and optionally export it.
- **Syntax:** `ustaad md toc [OPTIONS] {INPUT}`

#### Arguments & Options

```text
Usage: ustaad md toc [OPTIONS] {INPUT}

  Generate a Markdown table of contents and optionally export it.

Arguments:
  INPUT <str>  Required source Markdown file.  [required]

Options:
  --min-level <int>            Minimum heading level to include (1-6).
                               [default: 1]
  --max-level <int>            Maximum heading level to include (1-6).
                               [default: 6]
  -o, --output OUTPUT          Optional destination file (must not already
                               exist).
  --dry-run                    Preview export without creating or modifying
                               files.
  --format [plain|human|json]  Output format: plain, human, or json.  [default:
                               human]
  --help                       Show this message and exit.
```

#### Examples (Syntax-Verified)

```bash
ustaad md toc --help
ustaad md toc input.txt --output output.txt --dry-run
```

#### Output & Exit Behavior

Writes structured results to `stdout` (supporting `--format` where listed above) and diagnostics to `stderr`. See [Command Reference](../command-reference.md) for the shared exit-code contract (`0..6`, `130`).

## Related Documentation

[Command Reference](../command-reference.md) · [Quick Start](../quick-start.md)
