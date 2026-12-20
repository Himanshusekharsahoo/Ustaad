# `project` Toolkit

**Purpose:** Static project analysis.
**Availability:** Active (`5` read-only commands)

## Command Inventory

| Command | Status | Summary |
|---|---|---|
| [`ustaad project audit`](#ustaad-project-audit) | Active | Execute the `project.audit` command. |
| [`ustaad project dependencies`](#ustaad-project-dependencies) | Active | Execute the `project.dependencies` command. |
| [`ustaad project detect`](#ustaad-project-detect) | Active | Execute the `project.detect` command. |
| [`ustaad project health`](#ustaad-project-health) | Active | Execute the `project.health` command. |
| [`ustaad project structure`](#ustaad-project-structure) | Active | Execute the `project.structure` command. |

## Toolkit Safety & Limitations

- Strictly static, offline, and read-only; never executes project code or build scripts.

## Command Reference

### `ustaad project audit`

- **Status:** Active
- **Purpose:** Execute the `project.audit` command.
- **Syntax:** `ustaad project audit [OPTIONS] [target]`

#### Arguments & Options

```text
Usage: ustaad project audit [OPTIONS] [target]

Arguments:
  target <str>  [default: .]

Options:
  --format <str>                  [default: human]
  --include <list[str]>
  --exclude <list[str]>
  --include-hidden / --no-include-hidden
                                  [default: include-hidden]
  --no-gitignore
  --limit <int range>             [x>=1]
  --help                          Show this message and exit.
```

#### Examples (Syntax-Verified)

```bash
ustaad project audit --help
ustaad project audit --format json
```

#### Output & Exit Behavior

Writes structured results to `stdout` (supporting `--format` where listed above) and diagnostics to `stderr`. See [Command Reference](../command-reference.md) for the shared exit-code contract (`0..6`, `130`).

### `ustaad project dependencies`

- **Status:** Active
- **Purpose:** Execute the `project.dependencies` command.
- **Syntax:** `ustaad project dependencies [OPTIONS] [target]`

#### Arguments & Options

```text
Usage: ustaad project dependencies [OPTIONS] [target]

Arguments:
  target <str>  [default: .]

Options:
  --format <str>                  [default: human]
  --include <list[str]>
  --exclude <list[str]>
  --include-hidden / --no-include-hidden
                                  [default: include-hidden]
  --no-gitignore
  --limit <int range>             [x>=1]
  --help                          Show this message and exit.
```

#### Examples (Syntax-Verified)

```bash
ustaad project dependencies --help
ustaad project dependencies --format json
```

#### Output & Exit Behavior

Writes structured results to `stdout` (supporting `--format` where listed above) and diagnostics to `stderr`. See [Command Reference](../command-reference.md) for the shared exit-code contract (`0..6`, `130`).

### `ustaad project detect`

- **Status:** Active
- **Purpose:** Execute the `project.detect` command.
- **Syntax:** `ustaad project detect [OPTIONS] [target]`

#### Arguments & Options

```text
Usage: ustaad project detect [OPTIONS] [target]

Arguments:
  target <str>  [default: .]

Options:
  --format <str>                  [default: human]
  --include <list[str]>
  --exclude <list[str]>
  --include-hidden / --no-include-hidden
                                  [default: include-hidden]
  --no-gitignore
  --limit <int range>             [x>=1]
  --help                          Show this message and exit.
```

#### Examples (Syntax-Verified)

```bash
ustaad project detect --help
ustaad project detect --format json
```

#### Output & Exit Behavior

Writes structured results to `stdout` (supporting `--format` where listed above) and diagnostics to `stderr`. See [Command Reference](../command-reference.md) for the shared exit-code contract (`0..6`, `130`).

### `ustaad project health`

- **Status:** Active
- **Purpose:** Execute the `project.health` command.
- **Syntax:** `ustaad project health [OPTIONS] [target]`

#### Arguments & Options

```text
Usage: ustaad project health [OPTIONS] [target]

Arguments:
  target <str>  [default: .]

Options:
  --format <str>                  [default: human]
  --include <list[str]>
  --exclude <list[str]>
  --include-hidden / --no-include-hidden
                                  [default: include-hidden]
  --no-gitignore
  --limit <int range>             [x>=1]
  --help                          Show this message and exit.
```

#### Examples (Syntax-Verified)

```bash
ustaad project health --help
ustaad project health --format json
```

#### Output & Exit Behavior

Writes structured results to `stdout` (supporting `--format` where listed above) and diagnostics to `stderr`. See [Command Reference](../command-reference.md) for the shared exit-code contract (`0..6`, `130`).

### `ustaad project structure`

- **Status:** Active
- **Purpose:** Execute the `project.structure` command.
- **Syntax:** `ustaad project structure [OPTIONS] [target]`

#### Arguments & Options

```text
Usage: ustaad project structure [OPTIONS] [target]

Arguments:
  target <str>  [default: .]

Options:
  --format <str>                  [default: human]
  --include <list[str]>
  --exclude <list[str]>
  --include-hidden / --no-include-hidden
                                  [default: include-hidden]
  --no-gitignore
  --limit <int range>             [x>=1]
  --help                          Show this message and exit.
```

#### Examples (Syntax-Verified)

```bash
ustaad project structure --help
ustaad project structure --format json
```

#### Output & Exit Behavior

Writes structured results to `stdout` (supporting `--format` where listed above) and diagnostics to `stderr`. See [Command Reference](../command-reference.md) for the shared exit-code contract (`0..6`, `130`).

## Related Documentation

[Command Reference](../command-reference.md) · [Deps Toolkit](deps.md)
