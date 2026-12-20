# `code` Toolkit

**Purpose:** Offline, read-only source code analysis utilities.
**Availability:** Active (`5` read-only commands)

## Command Inventory

| Command | Status | Summary |
|---|---|---|
| [`ustaad code languages`](#ustaad-code-languages) | Active | Rank detected programming languages deterministically. |
| [`ustaad code largest`](#ustaad-code-largest) | Active | List largest source files using bounded top-N retention. |
| [`ustaad code stats`](#ustaad-code-stats) | Active | Summarize source code lines, comment density, and languages read-only. |
| [`ustaad code todos`](#ustaad-code-todos) | Active | Extract TODO/FIXME/HACK/XXX/BUG markers from source comments read-only. |
| [`ustaad code tree`](#ustaad-code-tree) | Active | Display a deterministic, safe project directory tree. |

## Toolkit Safety & Limitations

- Strictly offline and read-only; respects `.gitignore` and mandatory exclusions (`.git`, `.venv`, `__pycache__`).
- Refuses unsafe symbolic links, hard-linked files, junctions, and protected paths.

## Command Reference

### `ustaad code languages`

- **Status:** Active
- **Purpose:** Rank detected programming languages deterministically.
- **Syntax:** `ustaad code languages [OPTIONS] [PATH]`

#### Arguments & Options

```text
Usage: ustaad code languages [OPTIONS] [PATH]

  Rank detected programming languages deterministically.

Arguments:
  PATH <str>  Target directory or source file.  [default: .]

Options:
  --by <str>                      Rank by 'lines' (code lines), 'files', or
                                  'size'.  [default: lines]
  --lang, --language <list[str]>  Filter by canonical language ID or name.
  --include <list[str]>           Include files matching glob pattern.
  --exclude <list[str]>           Exclude paths matching glob pattern.
  --include-hidden, --hidden      Include hidden files and directories (except
                                  mandatory safety dirs).
  --no-gitignore                  Do not apply nested .gitignore rules.
  --no-default-excludes           Disable ordinary dependency/build directory
                                  exclusions.
  --format [plain|human|json]     Result output format: plain, human, or json.
                                  [default: human]
  --help                          Show this message and exit.
```

#### Examples (Syntax-Verified)

```bash
ustaad code languages --help
ustaad code languages --format json
```

#### Output & Exit Behavior

Writes structured results to `stdout` (supporting `--format` where listed above) and diagnostics to `stderr`. See [Command Reference](../command-reference.md) for the shared exit-code contract (`0..6`, `130`).

### `ustaad code largest`

- **Status:** Active
- **Purpose:** List largest source files using bounded top-N retention.
- **Syntax:** `ustaad code largest [OPTIONS] [PATH]`

#### Arguments & Options

```text
Usage: ustaad code largest [OPTIONS] [PATH]

  List largest source files using bounded top-N retention.

Arguments:
  PATH <str>  Target directory or source file.  [default: .]

Options:
  --by <str>                      Rank by 'lines' (physical), 'code', or 'size'.
                                  [default: lines]
  --top <int range>               Maximum files to return (0-100).  [default:
                                  10; 0<=x<=100]
  --min-lines <int range>         Minimum physical lines threshold.  [default:
                                  0; x>=0]
  --lang, --language <list[str]>  Filter by canonical language ID or name.
  --include <list[str]>           Include files matching glob pattern.
  --exclude <list[str]>           Exclude paths matching glob pattern.
  --include-hidden, --hidden      Include hidden files and directories (except
                                  mandatory safety dirs).
  --no-gitignore                  Do not apply nested .gitignore rules.
  --no-default-excludes           Disable ordinary dependency/build directory
                                  exclusions.
  --format [plain|human|json]     Result output format: plain, human, or json.
                                  [default: human]
  --help                          Show this message and exit.
```

#### Examples (Syntax-Verified)

```bash
ustaad code largest --help
ustaad code largest --format json
```

#### Output & Exit Behavior

Writes structured results to `stdout` (supporting `--format` where listed above) and diagnostics to `stderr`. See [Command Reference](../command-reference.md) for the shared exit-code contract (`0..6`, `130`).

### `ustaad code stats`

- **Status:** Active
- **Purpose:** Summarize source code lines, comment density, and languages read-only.
- **Syntax:** `ustaad code stats [OPTIONS] [PATH]`

#### Arguments & Options

```text
Usage: ustaad code stats [OPTIONS] [PATH]

  Summarize source code lines, comment density, and languages read-only.

Arguments:
  PATH <str>  Target directory or source file.  [default: .]

Options:
  --lang, --language <list[str]>  Filter by canonical language ID or name.
  --include <list[str]>           Include files matching glob pattern.
  --exclude <list[str]>           Exclude paths matching glob pattern.
  --include-hidden, --hidden      Include hidden files and directories (except
                                  mandatory safety dirs).
  --no-gitignore                  Do not apply nested .gitignore rules.
  --no-default-excludes           Disable ordinary dependency/build directory
                                  exclusions.
  --format [plain|human|json]     Result output format: plain, human, or json.
                                  [default: human]
  --help                          Show this message and exit.
```

#### Examples (Syntax-Verified)

```bash
ustaad code stats --help
ustaad code stats --format json
```

#### Output & Exit Behavior

Writes structured results to `stdout` (supporting `--format` where listed above) and diagnostics to `stderr`. See [Command Reference](../command-reference.md) for the shared exit-code contract (`0..6`, `130`).

### `ustaad code todos`

- **Status:** Active
- **Purpose:** Extract TODO/FIXME/HACK/XXX/BUG markers from source comments read-only.
- **Syntax:** `ustaad code todos [OPTIONS] [PATH]`

#### Arguments & Options

```text
Usage: ustaad code todos [OPTIONS] [PATH]

  Extract TODO/FIXME/HACK/XXX/BUG markers from source comments read-only.

Arguments:
  PATH <str>  Target directory or source file.  [default: .]

Options:
  --tag <list[str]>               Filter for specific marker tags (e.g. TODO,
                                  FIXME).
  --limit <int range>             Maximum matches returned (0-1000).  [default:
                                  100; 0<=x<=1000]
  --lang, --language <list[str]>  Filter by canonical language ID or name.
  --include <list[str]>           Include files matching glob pattern.
  --exclude <list[str]>           Exclude paths matching glob pattern.
  --include-hidden, --hidden      Include hidden files and directories (except
                                  mandatory safety dirs).
  --no-gitignore                  Do not apply nested .gitignore rules.
  --no-default-excludes           Disable ordinary dependency/build directory
                                  exclusions.
  --format [plain|human|json]     Result output format: plain, human, or json.
                                  [default: human]
  --help                          Show this message and exit.
```

#### Examples (Syntax-Verified)

```bash
ustaad code todos --help
ustaad code todos --format json
```

#### Output & Exit Behavior

Writes structured results to `stdout` (supporting `--format` where listed above) and diagnostics to `stderr`. See [Command Reference](../command-reference.md) for the shared exit-code contract (`0..6`, `130`).

### `ustaad code tree`

- **Status:** Active
- **Purpose:** Display a deterministic, safe project directory tree.
- **Syntax:** `ustaad code tree [OPTIONS] [DIRECTORY]`

#### Arguments & Options

```text
Usage: ustaad code tree [OPTIONS] [DIRECTORY]

  Display a deterministic, safe project directory tree.

Arguments:
  DIRECTORY <str>  Target project directory.  [default: .]

Options:
  --depth <int range>             Maximum displayed directory depth (0-32).
                                  [default: 3; 0<=x<=32]
  --dirs-only                     Display directories only.
  --show-size                     Display individual file sizes.
  --show-lines                    Analyze and display physical source line
                                  counts.
  --ascii                         Use ASCII connectors instead of Unicode.
  --code-only                     Show only recognized source files and their
                                  parent directories.
  --lang, --language <list[str]>  Filter by canonical language ID or name.
  --include <list[str]>           Include files matching glob pattern.
  --exclude <list[str]>           Exclude paths matching glob pattern.
  --include-hidden, --hidden      Include hidden files and directories (except
                                  mandatory safety dirs).
  --no-gitignore                  Do not apply nested .gitignore rules.
  --no-default-excludes           Disable ordinary dependency/build directory
                                  exclusions.
  --format [plain|human|json]     Result output format: plain, human, or json.
                                  [default: human]
  --help                          Show this message and exit.
```

#### Examples (Syntax-Verified)

```bash
ustaad code tree --help
ustaad code tree --format json
```

#### Output & Exit Behavior

Writes structured results to `stdout` (supporting `--format` where listed above) and diagnostics to `stderr`. See [Command Reference](../command-reference.md) for the shared exit-code contract (`0..6`, `130`).

## Related Documentation

[Command Reference](../command-reference.md) · [Quick Start](../quick-start.md)
