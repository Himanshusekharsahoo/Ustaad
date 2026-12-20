# `git` Toolkit

**Purpose:** Read-only Git repository inspection.
**Availability:** Active (`8` read-only commands)

## Command Inventory

| Command | Status | Summary |
|---|---|---|
| [`ustaad git branches`](#ustaad-git-branches) | Active | Applicable options besides --format: --compare --stale --stale-days. Other shared options are ignored. |
| [`ustaad git contributors`](#ustaad-git-contributors) | Active | Applicable options besides --format: --limit --author --since --until. Other shared options are ignored. |
| [`ustaad git history`](#ustaad-git-history) | Active | Applicable options besides --format: --limit --author --path --message --revision --blame --since --until. Other shared options are ignored. |
| [`ustaad git large`](#ustaad-git-large) | Active | Applicable options besides --format: --limit --minimum --extension --history --storage --history-limit. Other shared options are ignored. |
| [`ustaad git overview`](#ustaad-git-overview) | Active | Applicable options besides --format: --health. Other shared options are ignored. |
| [`ustaad git staged`](#ustaad-git-staged) | Active | Applicable options besides --format: --review --threshold. Other shared options are ignored. |
| [`ustaad git stats`](#ustaad-git-stats) | Active | Applicable options besides --format: --limit --since --until --group. Other shared options are ignored. |
| [`ustaad git status`](#ustaad-git-status) | Active | Applicable options besides --format: none. Other shared options are ignored. |

## Toolkit Safety & Limitations

- Strictly read-only; never stages, commits, resets, or pushes changes.
- Requires `git` on `PATH` and a valid non-linked repository layout.

## Command Reference

### `ustaad git branches`

- **Status:** Active
- **Purpose:** Applicable options besides --format: --compare --stale --stale-days. Other shared options are ignored.
- **Syntax:** `ustaad git branches [OPTIONS] [target]`

#### Arguments & Options

```text
Usage: ustaad git branches [OPTIONS] [target]

  Applicable options besides --format: --compare --stale --stale-days. Other
  shared options are ignored.

Arguments:
  target <str>  [default: .]

Options:
  --limit <int range>          [default: 20; 0<=x<=1000]
  --format <str>               [default: human]
  --health
  --compare <str>
  --stale
  --author <str>
  --path <str>
  --message <str>
  --revision <str>
  --blame <str>
  --since <str>
  --until <str>
  --group <str>                [default: day]
  --review
  --threshold <int>            [default: 10485760]
  --minimum <int>              [default: 10485760]
  --extension <str>
  --history
  --stale-days <int range>     Complete days of inactivity (default 90).
                               Requires --stale.  [x>=1]
  --history-limit <int range>  HEAD commits to inspect (default 64). Requires
                               --history.  [1<=x<=1000]
  --storage
  --help                       Show this message and exit.
```

#### Examples (Syntax-Verified)

```bash
ustaad git branches --help
ustaad git branches --format json
```

#### Output & Exit Behavior

Writes structured results to `stdout` (supporting `--format` where listed above) and diagnostics to `stderr`. See [Command Reference](../command-reference.md) for the shared exit-code contract (`0..6`, `130`).

### `ustaad git contributors`

- **Status:** Active
- **Purpose:** Applicable options besides --format: --limit --author --since --until. Other shared options are ignored.
- **Syntax:** `ustaad git contributors [OPTIONS] [target]`

#### Arguments & Options

```text
Usage: ustaad git contributors [OPTIONS] [target]

  Applicable options besides --format: --limit --author --since --until. Other
  shared options are ignored.

Arguments:
  target <str>  [default: .]

Options:
  --limit <int range>          [default: 20; 0<=x<=1000]
  --format <str>               [default: human]
  --health
  --compare <str>
  --stale
  --author <str>
  --path <str>
  --message <str>
  --revision <str>
  --blame <str>
  --since <str>
  --until <str>
  --group <str>                [default: day]
  --review
  --threshold <int>            [default: 10485760]
  --minimum <int>              [default: 10485760]
  --extension <str>
  --history
  --stale-days <int range>     Complete days of inactivity (default 90).
                               Requires --stale.  [x>=1]
  --history-limit <int range>  HEAD commits to inspect (default 64). Requires
                               --history.  [1<=x<=1000]
  --storage
  --help                       Show this message and exit.
```

#### Examples (Syntax-Verified)

```bash
ustaad git contributors --help
ustaad git contributors --format json
```

#### Output & Exit Behavior

Writes structured results to `stdout` (supporting `--format` where listed above) and diagnostics to `stderr`. See [Command Reference](../command-reference.md) for the shared exit-code contract (`0..6`, `130`).

### `ustaad git history`

- **Status:** Active
- **Purpose:** Applicable options besides --format: --limit --author --path --message --revision --blame --since --until. Other shared options are ignored.
- **Syntax:** `ustaad git history [OPTIONS] [target]`

#### Arguments & Options

```text
Usage: ustaad git history [OPTIONS] [target]

  Applicable options besides --format: --limit --author --path --message
  --revision --blame --since --until. Other shared options are ignored.

Arguments:
  target <str>  [default: .]

Options:
  --limit <int range>          [default: 20; 0<=x<=1000]
  --format <str>               [default: human]
  --health
  --compare <str>
  --stale
  --author <str>
  --path <str>
  --message <str>
  --revision <str>
  --blame <str>
  --since <str>
  --until <str>
  --group <str>                [default: day]
  --review
  --threshold <int>            [default: 10485760]
  --minimum <int>              [default: 10485760]
  --extension <str>
  --history
  --stale-days <int range>     Complete days of inactivity (default 90).
                               Requires --stale.  [x>=1]
  --history-limit <int range>  HEAD commits to inspect (default 64). Requires
                               --history.  [1<=x<=1000]
  --storage
  --help                       Show this message and exit.
```

#### Examples (Syntax-Verified)

```bash
ustaad git history --help
ustaad git history --format json
```

#### Output & Exit Behavior

Writes structured results to `stdout` (supporting `--format` where listed above) and diagnostics to `stderr`. See [Command Reference](../command-reference.md) for the shared exit-code contract (`0..6`, `130`).

### `ustaad git large`

- **Status:** Active
- **Purpose:** Applicable options besides --format: --limit --minimum --extension --history --storage --history-limit. Other shared options are ignored.
- **Syntax:** `ustaad git large [OPTIONS] [target]`

#### Arguments & Options

```text
Usage: ustaad git large [OPTIONS] [target]

  Applicable options besides --format: --limit --minimum --extension --history
  --storage --history-limit. Other shared options are ignored.

Arguments:
  target <str>  [default: .]

Options:
  --limit <int range>          [default: 20; 0<=x<=1000]
  --format <str>               [default: human]
  --health
  --compare <str>
  --stale
  --author <str>
  --path <str>
  --message <str>
  --revision <str>
  --blame <str>
  --since <str>
  --until <str>
  --group <str>                [default: day]
  --review
  --threshold <int>            [default: 10485760]
  --minimum <int>              [default: 10485760]
  --extension <str>
  --history
  --stale-days <int range>     Complete days of inactivity (default 90).
                               Requires --stale.  [x>=1]
  --history-limit <int range>  HEAD commits to inspect (default 64). Requires
                               --history.  [1<=x<=1000]
  --storage
  --help                       Show this message and exit.
```

#### Examples (Syntax-Verified)

```bash
ustaad git large --help
ustaad git large --format json
```

#### Output & Exit Behavior

Writes structured results to `stdout` (supporting `--format` where listed above) and diagnostics to `stderr`. See [Command Reference](../command-reference.md) for the shared exit-code contract (`0..6`, `130`).

### `ustaad git overview`

- **Status:** Active
- **Purpose:** Applicable options besides --format: --health. Other shared options are ignored.
- **Syntax:** `ustaad git overview [OPTIONS] [target]`

#### Arguments & Options

```text
Usage: ustaad git overview [OPTIONS] [target]

  Applicable options besides --format: --health. Other shared options are
  ignored.

Arguments:
  target <str>  [default: .]

Options:
  --limit <int range>          [default: 20; 0<=x<=1000]
  --format <str>               [default: human]
  --health
  --compare <str>
  --stale
  --author <str>
  --path <str>
  --message <str>
  --revision <str>
  --blame <str>
  --since <str>
  --until <str>
  --group <str>                [default: day]
  --review
  --threshold <int>            [default: 10485760]
  --minimum <int>              [default: 10485760]
  --extension <str>
  --history
  --stale-days <int range>     Complete days of inactivity (default 90).
                               Requires --stale.  [x>=1]
  --history-limit <int range>  HEAD commits to inspect (default 64). Requires
                               --history.  [1<=x<=1000]
  --storage
  --help                       Show this message and exit.
```

#### Examples (Syntax-Verified)

```bash
ustaad git overview --help
ustaad git overview --format json
```

#### Output & Exit Behavior

Writes structured results to `stdout` (supporting `--format` where listed above) and diagnostics to `stderr`. See [Command Reference](../command-reference.md) for the shared exit-code contract (`0..6`, `130`).

### `ustaad git staged`

- **Status:** Active
- **Purpose:** Applicable options besides --format: --review --threshold. Other shared options are ignored.
- **Syntax:** `ustaad git staged [OPTIONS] [target]`

#### Arguments & Options

```text
Usage: ustaad git staged [OPTIONS] [target]

  Applicable options besides --format: --review --threshold. Other shared
  options are ignored.

Arguments:
  target <str>  [default: .]

Options:
  --limit <int range>          [default: 20; 0<=x<=1000]
  --format <str>               [default: human]
  --health
  --compare <str>
  --stale
  --author <str>
  --path <str>
  --message <str>
  --revision <str>
  --blame <str>
  --since <str>
  --until <str>
  --group <str>                [default: day]
  --review
  --threshold <int>            [default: 10485760]
  --minimum <int>              [default: 10485760]
  --extension <str>
  --history
  --stale-days <int range>     Complete days of inactivity (default 90).
                               Requires --stale.  [x>=1]
  --history-limit <int range>  HEAD commits to inspect (default 64). Requires
                               --history.  [1<=x<=1000]
  --storage
  --help                       Show this message and exit.
```

#### Examples (Syntax-Verified)

```bash
ustaad git staged --help
ustaad git staged --format json
```

#### Output & Exit Behavior

Writes structured results to `stdout` (supporting `--format` where listed above) and diagnostics to `stderr`. See [Command Reference](../command-reference.md) for the shared exit-code contract (`0..6`, `130`).

### `ustaad git stats`

- **Status:** Active
- **Purpose:** Applicable options besides --format: --limit --since --until --group. Other shared options are ignored.
- **Syntax:** `ustaad git stats [OPTIONS] [target]`

#### Arguments & Options

```text
Usage: ustaad git stats [OPTIONS] [target]

  Applicable options besides --format: --limit --since --until --group. Other
  shared options are ignored.

Arguments:
  target <str>  [default: .]

Options:
  --limit <int range>          [default: 20; 0<=x<=1000]
  --format <str>               [default: human]
  --health
  --compare <str>
  --stale
  --author <str>
  --path <str>
  --message <str>
  --revision <str>
  --blame <str>
  --since <str>
  --until <str>
  --group <str>                [default: day]
  --review
  --threshold <int>            [default: 10485760]
  --minimum <int>              [default: 10485760]
  --extension <str>
  --history
  --stale-days <int range>     Complete days of inactivity (default 90).
                               Requires --stale.  [x>=1]
  --history-limit <int range>  HEAD commits to inspect (default 64). Requires
                               --history.  [1<=x<=1000]
  --storage
  --help                       Show this message and exit.
```

#### Examples (Syntax-Verified)

```bash
ustaad git stats --help
ustaad git stats --format json
```

#### Output & Exit Behavior

Writes structured results to `stdout` (supporting `--format` where listed above) and diagnostics to `stderr`. See [Command Reference](../command-reference.md) for the shared exit-code contract (`0..6`, `130`).

### `ustaad git status`

- **Status:** Active
- **Purpose:** Applicable options besides --format: none. Other shared options are ignored.
- **Syntax:** `ustaad git status [OPTIONS] [target]`

#### Arguments & Options

```text
Usage: ustaad git status [OPTIONS] [target]

  Applicable options besides --format: none. Other shared options are ignored.

Arguments:
  target <str>  [default: .]

Options:
  --limit <int range>          [default: 20; 0<=x<=1000]
  --format <str>               [default: human]
  --health
  --compare <str>
  --stale
  --author <str>
  --path <str>
  --message <str>
  --revision <str>
  --blame <str>
  --since <str>
  --until <str>
  --group <str>                [default: day]
  --review
  --threshold <int>            [default: 10485760]
  --minimum <int>              [default: 10485760]
  --extension <str>
  --history
  --stale-days <int range>     Complete days of inactivity (default 90).
                               Requires --stale.  [x>=1]
  --history-limit <int range>  HEAD commits to inspect (default 64). Requires
                               --history.  [1<=x<=1000]
  --storage
  --help                       Show this message and exit.
```

#### Examples (Syntax-Verified)

```bash
ustaad git status --help
ustaad git status --format json
```

#### Output & Exit Behavior

Writes structured results to `stdout` (supporting `--format` where listed above) and diagnostics to `stderr`. See [Command Reference](../command-reference.md) for the shared exit-code contract (`0..6`, `130`).

## Related Documentation

[Command Reference](../command-reference.md) · [Quick Start](../quick-start.md)
