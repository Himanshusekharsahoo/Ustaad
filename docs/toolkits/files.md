# `files` Toolkit

**Purpose:** Filesystem discovery, integrity, and safe management utilities.
**Availability:** Active (`13` commands)

## Command Inventory

| Command | Status | Summary |
|---|---|---|
| [`ustaad files checksum`](#ustaad-files-checksum) | Active | Calculate or verify cryptographic/CRC32 checksums for regular files. |
| [`ustaad files diff`](#ustaad-files-diff) | Active | Execute the `files.diff` command. |
| [`ustaad files duplicates`](#ustaad-files-duplicates) | Active | Detect byte-verified groups of identical regular files read-only. |
| [`ustaad files find`](#ustaad-files-find) | Active | Execute the `files.find` command. |
| [`ustaad files inspect`](#ustaad-files-inspect) | Active | Execute the `files.inspect` command. |
| [`ustaad files large`](#ustaad-files-large) | Active | Execute the `files.large` command. |
| [`ustaad files manifest`](#ustaad-files-manifest) | Active | Create or verify deterministic versioned JSON integrity manifests. |
| [`ustaad files organize`](#ustaad-files-organize) | Active | Safely organize files into structured subfolders with transaction journaling. |
| [`ustaad files rename`](#ustaad-files-rename) | Active | Safely batch-rename files with collision preflight and transaction journaling. |
| [`ustaad files report`](#ustaad-files-report) | Active | Execute the `files.report` command. |
| [`ustaad files size`](#ustaad-files-size) | Active | Execute the `files.size` command. |
| [`ustaad files undo`](#ustaad-files-undo) | Active | List recorded file transactions or safely preview/undo eligible ones. |
| [`ustaad files validate`](#ustaad-files-validate) | Active | Execute the `files.validate` command. |

## Toolkit Safety & Limitations

- Discovery, hashing, diff, and validation commands are strictly read-only.
- Refuses unsafe symbolic links, hard-linked regular files (`st_nlink != 1`), and Windows NTFS junctions.
- `files validate` classifies symlinks under `FV009` and junctions/reparse points under `FV010`.
- `--created-within` depends on OS birth-timestamp availability; on Linux, entries without birth metadata are conservatively excluded and reported.

## Command Reference

### `ustaad files checksum`

- **Status:** Active
- **Purpose:** Calculate or verify cryptographic/CRC32 checksums for regular files.
- **Syntax:** `ustaad files checksum [OPTIONS] [files]...`

#### Arguments & Options

```text
Usage: ustaad files checksum [OPTIONS] [files]...

  Calculate or verify cryptographic/CRC32 checksums for regular files.

Arguments:
  files... <list[str]>

Options:
  --algorithm <str>  [default: sha256]
  --verify <str>
  --format <str>     [default: human]
  --help             Show this message and exit.
```

#### Examples (Syntax-Verified)

```bash
ustaad files checksum --help
ustaad files checksum --format json
```

#### Output & Exit Behavior

Writes structured results to `stdout` (supporting `--format` where listed above) and diagnostics to `stderr`. See [Command Reference](../command-reference.md) for the shared exit-code contract (`0..6`, `130`).

### `ustaad files diff`

- **Status:** Active
- **Purpose:** Execute the `files.diff` command.
- **Syntax:** `ustaad files diff [OPTIONS] {left} {right}`

#### Arguments & Options

```text
Usage: ustaad files diff [OPTIONS] {left} {right}

Arguments:
  left <str>   [required]
  right <str>  [required]

Options:
  --by <str>                      [default: metadata]
  --algorithm <str>
  --recursive / --no-recursive    [default: no-recursive]
  --depth <int>
  --include <list[str]>
  --exclude <list[str]>
  --include-hidden / --no-include-hidden
                                  [default: no-include-hidden]
  --no-gitignore / --no-no-gitignore
                                  [default: no-no-gitignore]
  --no-default-excludes / --no-no-default-excludes
                                  [default: no-no-default-excludes]
  --limit <int>                   [default: 100]
  --format <str>                  [default: human]
  --help                          Show this message and exit.
```

#### Examples (Syntax-Verified)

```bash
ustaad files diff --help
ustaad files diff --format json
```

#### Output & Exit Behavior

Writes structured results to `stdout` (supporting `--format` where listed above) and diagnostics to `stderr`. See [Command Reference](../command-reference.md) for the shared exit-code contract (`0..6`, `130`).

### `ustaad files duplicates`

- **Status:** Active
- **Purpose:** Detect byte-verified groups of identical regular files read-only.
- **Syntax:** `ustaad files duplicates [OPTIONS] [target]`

#### Arguments & Options

```text
Usage: ustaad files duplicates [OPTIONS] [target]

  Detect byte-verified groups of identical regular files read-only.

Arguments:
  target <str>

Options:
  --recursive / --no-recursive    [default: no-recursive]
  --depth <int>
  --min-size <str>                [default: 0]
  --extension, --ext <list[str]>
  --include <list[str]>
  --exclude <list[str]>
  --include-hidden / --no-include-hidden
                                  [default: no-include-hidden]
  --no-gitignore / --no-no-gitignore
                                  [default: no-no-gitignore]
  --no-default-excludes / --no-no-default-excludes
                                  [default: no-no-default-excludes]
  --top <int>                     [default: 20]
  --format <str>                  [default: human]
  --help                          Show this message and exit.
```

#### Examples (Syntax-Verified)

```bash
ustaad files duplicates --help
ustaad files duplicates --format json
```

#### Output & Exit Behavior

Writes structured results to `stdout` (supporting `--format` where listed above) and diagnostics to `stderr`. See [Command Reference](../command-reference.md) for the shared exit-code contract (`0..6`, `130`).

### `ustaad files find`

- **Status:** Active
- **Purpose:** Execute the `files.find` command.
- **Syntax:** `ustaad files find [OPTIONS] [target]`

#### Arguments & Options

```text
Usage: ustaad files find [OPTIONS] [target]

Arguments:
  target <str>

Options:
  --name <list[str]>
  --ext <list[str]>
  --type <str>                    [default: any]
  --min-size <str>
  --max-size <str>
  --recursive / --no-recursive    [default: no-recursive]
  --depth <int>
  --include <list[str]>
  --exclude <list[str]>
  --include-hidden / --no-include-hidden
                                  [default: no-include-hidden]
  --no-default-excludes / --no-no-default-excludes
                                  [default: no-no-default-excludes]
  --empty / --no-empty            [default: no-empty]
  --case-sensitive / --no-case-sensitive
                                  [default: no-case-sensitive]
  --modified-within <str>
  --modified-before <str>
  --modified-after <str>
  --created-within <str>
  --sort <str>                    [default: path]
  --descending / --no-descending  [default: no-descending]
  --limit <int>                   [default: 100]
  --format <str>                  [default: human]
  --help                          Show this message and exit.
```

#### Examples (Syntax-Verified)

```bash
ustaad files find --help
ustaad files find --format json
```

#### Output & Exit Behavior

Writes structured results to `stdout` (supporting `--format` where listed above) and diagnostics to `stderr`. See [Command Reference](../command-reference.md) for the shared exit-code contract (`0..6`, `130`).

### `ustaad files inspect`

- **Status:** Active
- **Purpose:** Execute the `files.inspect` command.
- **Syntax:** `ustaad files inspect [OPTIONS] {target}`

#### Arguments & Options

```text
Usage: ustaad files inspect [OPTIONS] {target}

Arguments:
  target <str>  [required]

Options:
  --hex
  --bytes <int>
  --checksum
  --algorithm <str>
  --format <str>     [default: human]
  --help             Show this message and exit.
```

#### Examples (Syntax-Verified)

```bash
ustaad files inspect --help
ustaad files inspect --format json
```

#### Output & Exit Behavior

Writes structured results to `stdout` (supporting `--format` where listed above) and diagnostics to `stderr`. See [Command Reference](../command-reference.md) for the shared exit-code contract (`0..6`, `130`).

### `ustaad files large`

- **Status:** Active
- **Purpose:** Execute the `files.large` command.
- **Syntax:** `ustaad files large [OPTIONS] [target]`

#### Arguments & Options

```text
Usage: ustaad files large [OPTIONS] [target]

Arguments:
  target <str>

Options:
  --min-size <str>                [default: 10MiB]
  --top <int>                     [default: 20]
  --recursive / --no-recursive    [default: no-recursive]
  --depth <int>
  --ext <list[str]>
  --include <list[str]>
  --exclude <list[str]>
  --include-hidden / --no-include-hidden
                                  [default: no-include-hidden]
  --no-default-excludes / --no-no-default-excludes
                                  [default: no-no-default-excludes]
  --format <str>                  [default: human]
  --help                          Show this message and exit.
```

#### Examples (Syntax-Verified)

```bash
ustaad files large --help
ustaad files large --format json
```

#### Output & Exit Behavior

Writes structured results to `stdout` (supporting `--format` where listed above) and diagnostics to `stderr`. See [Command Reference](../command-reference.md) for the shared exit-code contract (`0..6`, `130`).

### `ustaad files manifest`

- **Status:** Active
- **Purpose:** Create or verify deterministic versioned JSON integrity manifests.
- **Syntax:** `ustaad files manifest [OPTIONS] {target}`

#### Arguments & Options

```text
Usage: ustaad files manifest [OPTIONS] {target}

  Create or verify deterministic versioned JSON integrity manifests.

Arguments:
  target <str>  [required]

Options:
  --create
  --verify <str>
  -o, --output <str>
  --algorithm <str>
  --recursive / --no-recursive    [default: recursive]
  --depth <int>
  --include <list[str]>
  --exclude <list[str]>
  --include-hidden / --no-include-hidden
                                  [default: no-include-hidden]
  --no-gitignore / --no-no-gitignore
                                  [default: no-no-gitignore]
  --no-default-excludes / --no-no-default-excludes
                                  [default: no-no-default-excludes]
  --limit <int>                   [default: 100]
  --format <str>                  [default: human]
  --help                          Show this message and exit.
```

#### Examples (Syntax-Verified)

```bash
ustaad files manifest --help
ustaad files manifest --format json
```

#### Output & Exit Behavior

Writes structured results to `stdout` (supporting `--format` where listed above) and diagnostics to `stderr`. See [Command Reference](../command-reference.md) for the shared exit-code contract (`0..6`, `130`).

### `ustaad files organize`

- **Status:** Active
- **Purpose:** Safely organize files into structured subfolders with transaction journaling.
- **Syntax:** `ustaad files organize [OPTIONS] [target]`

#### Arguments & Options

```text
Usage: ustaad files organize [OPTIONS] [target]

  Safely organize files into structured subfolders with transaction journaling.

Arguments:
  target <str>

Options:
  --by <str>                      [default: extension]
  --dest <str>
  --map <list[str]>
  --date-format <str>             [default: day]
  --on-conflict <str>             [default: abort]
  --recursive / --no-recursive    [default: no-recursive]
  --depth <int>
  --include <list[str]>
  --exclude <list[str]>
  --include-hidden / --no-include-hidden
                                  [default: no-include-hidden]
  --no-gitignore / --no-no-gitignore
                                  [default: no-no-gitignore]
  --no-default-excludes / --no-no-default-excludes
                                  [default: no-no-default-excludes]
  --limit <int>                   [default: 100]
  --execute / --no-execute        [default: no-execute]
  --dry-run / --no-dry-run        [default: no-dry-run]
  --format <str>                  [default: human]
  --help                          Show this message and exit.
```

#### Examples (Syntax-Verified)

```bash
ustaad files organize --help
ustaad files organize --format json
```

#### Output & Exit Behavior

Writes structured results to `stdout` (supporting `--format` where listed above) and diagnostics to `stderr`. See [Command Reference](../command-reference.md) for the shared exit-code contract (`0..6`, `130`).

### `ustaad files rename`

- **Status:** Active
- **Purpose:** Safely batch-rename files with collision preflight and transaction journaling.
- **Syntax:** `ustaad files rename [OPTIONS] [target]`

#### Arguments & Options

```text
Usage: ustaad files rename [OPTIONS] [target]

  Safely batch-rename files with collision preflight and transaction journaling.

Arguments:
  target <str>

Options:
  --prefix <str>
  --suffix <str>
  --find <str>
  --replace <str>
  --lowercase / --no-lowercase    [default: no-lowercase]
  --uppercase / --no-uppercase    [default: no-uppercase]
  --remove-spaces / --no-remove-spaces
                                  [default: no-remove-spaces]
  --replace-spaces <str>
  --number / --no-number          [default: no-number]
  --start <int>                   [default: 1]
  --pad <int>                     [default: 3]
  --ext <str>
  --recursive / --no-recursive    [default: no-recursive]
  --depth <int>
  --include <list[str]>
  --exclude <list[str]>
  --include-hidden / --no-include-hidden
                                  [default: no-include-hidden]
  --no-gitignore / --no-no-gitignore
                                  [default: no-no-gitignore]
  --no-default-excludes / --no-no-default-excludes
                                  [default: no-no-default-excludes]
  --limit <int>                   [default: 100]
  --execute / --no-execute        [default: no-execute]
  --dry-run / --no-dry-run        [default: no-dry-run]
  --format <str>                  [default: human]
  --help                          Show this message and exit.
```

#### Examples (Syntax-Verified)

```bash
ustaad files rename --help
ustaad files rename --format json
```

#### Output & Exit Behavior

Writes structured results to `stdout` (supporting `--format` where listed above) and diagnostics to `stderr`. See [Command Reference](../command-reference.md) for the shared exit-code contract (`0..6`, `130`).

### `ustaad files report`

- **Status:** Active
- **Purpose:** Execute the `files.report` command.
- **Syntax:** `ustaad files report [OPTIONS] [target]`

#### Arguments & Options

```text
Usage: ustaad files report [OPTIONS] [target]

Arguments:
  target <str>

Options:
  --recursive / --no-recursive    [default: no-recursive]
  --depth <int>
  --top <int>                     [default: 20]
  --include <list[str]>
  --exclude <list[str]>
  --include-hidden / --no-include-hidden
                                  [default: no-include-hidden]
  --no-gitignore / --no-no-gitignore
                                  [default: no-no-gitignore]
  --no-default-excludes / --no-no-default-excludes
                                  [default: no-no-default-excludes]
  --format <str>                  [default: human]
  -o, --output <str>
  --help                          Show this message and exit.
```

#### Examples (Syntax-Verified)

```bash
ustaad files report --help
ustaad files report --format json
```

#### Output & Exit Behavior

Writes structured results to `stdout` (supporting `--format` where listed above) and diagnostics to `stderr`. See [Command Reference](../command-reference.md) for the shared exit-code contract (`0..6`, `130`).

### `ustaad files size`

- **Status:** Active
- **Purpose:** Execute the `files.size` command.
- **Syntax:** `ustaad files size [OPTIONS] [target]`

#### Arguments & Options

```text
Usage: ustaad files size [OPTIONS] [target]

Arguments:
  target <str>

Options:
  --by <str>                      [default: directory]
  --recursive / --no-recursive    [default: no-recursive]
  --depth <int>
  --include <list[str]>
  --exclude <list[str]>
  --include-hidden / --no-include-hidden
                                  [default: no-include-hidden]
  --no-default-excludes / --no-no-default-excludes
                                  [default: no-no-default-excludes]
  --top <int>                     [default: 100]
  --format <str>                  [default: human]
  --help                          Show this message and exit.
```

#### Examples (Syntax-Verified)

```bash
ustaad files size --help
ustaad files size --format json
```

#### Output & Exit Behavior

Writes structured results to `stdout` (supporting `--format` where listed above) and diagnostics to `stderr`. See [Command Reference](../command-reference.md) for the shared exit-code contract (`0..6`, `130`).

### `ustaad files undo`

- **Status:** Active
- **Purpose:** List recorded file transactions or safely preview/undo eligible ones.
- **Syntax:** `ustaad files undo [OPTIONS]`

#### Arguments & Options

```text
Usage: ustaad files undo [OPTIONS]

  List recorded file transactions or safely preview/undo eligible ones.

Options:
  --list
  --id <str>
  --last / --no-last        [default: no-last]
  --target <str>
  --execute / --no-execute  [default: no-execute]
  --dry-run / --no-dry-run  [default: no-dry-run]
  --format <str>            [default: human]
  --help                    Show this message and exit.
```

#### Examples (Syntax-Verified)

```bash
ustaad files undo --help
ustaad files undo --format json
```

#### Output & Exit Behavior

Writes structured results to `stdout` (supporting `--format` where listed above) and diagnostics to `stderr`. See [Command Reference](../command-reference.md) for the shared exit-code contract (`0..6`, `130`).

### `ustaad files validate`

- **Status:** Active
- **Purpose:** Execute the `files.validate` command.
- **Syntax:** `ustaad files validate [OPTIONS] [target]`

#### Arguments & Options

```text
Usage: ustaad files validate [OPTIONS] [target]

Arguments:
  target <str>

Options:
  --profile <str>               [default: portable]
  --recursive / --no-recursive  [default: no-recursive]
  --depth <int>
  --strict / --no-strict        [default: no-strict]
  --max-name-length <int>
  --max-path-length <int>
  --limit <int>                 [default: 100]
  --format <str>                [default: human]
  --help                        Show this message and exit.
```

#### Examples (Syntax-Verified)

```bash
ustaad files validate --help
ustaad files validate --format json
```

#### Output & Exit Behavior

Writes structured results to `stdout` (supporting `--format` where listed above) and diagnostics to `stderr`. See [Command Reference](../command-reference.md) for the shared exit-code contract (`0..6`, `130`).

## Related Documentation

[Command Reference](../command-reference.md) · [Known Limitations](../known-limitations.md)
