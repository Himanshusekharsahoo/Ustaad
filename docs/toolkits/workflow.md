# `workflow` Toolkit

**Purpose:** Offline, bounded workflow orchestration.
**Availability:** Active (`5` commands)

## Command Inventory

| Command | Status | Summary |
|---|---|---|
| [`ustaad workflow list`](#ustaad-workflow-list) | Active | Execute the `workflow.list` command. |
| [`ustaad workflow preview`](#ustaad-workflow-preview) | Active | Execute the `workflow.preview` command. |
| [`ustaad workflow run`](#ustaad-workflow-run) | Active | Execute the `workflow.run` command. |
| [`ustaad workflow show`](#ustaad-workflow-show) | Active | Execute the `workflow.show` command. |
| [`ustaad workflow validate`](#ustaad-workflow-validate) | Active | Execute the `workflow.validate` command. |

## Toolkit Safety & Limitations

- Runs offline against allowlisted USTAAD operations only; never executes arbitrary shell commands.

## Command Reference

### `ustaad workflow list`

- **Status:** Active
- **Purpose:** Execute the `workflow.list` command.
- **Syntax:** `ustaad workflow list [OPTIONS]`

#### Arguments & Options

```text
Usage: ustaad workflow list [OPTIONS]

Options:
  -d, --definition <list[str]>
  --format [plain|human|json]   Result output format: plain, human, or json.
                                [default: human]
  --help                        Show this message and exit.
```

#### Examples (Syntax-Verified)

```bash
ustaad workflow list --help
ustaad workflow list --format json
```

#### Output & Exit Behavior

Writes structured results to `stdout` (supporting `--format` where listed above) and diagnostics to `stderr`. See [Command Reference](../command-reference.md) for the shared exit-code contract (`0..6`, `130`).

### `ustaad workflow preview`

- **Status:** Active
- **Purpose:** Execute the `workflow.preview` command.
- **Syntax:** `ustaad workflow preview [OPTIONS] {target}`

#### Arguments & Options

```text
Usage: ustaad workflow preview [OPTIONS] {target}

Arguments:
  target <str>  [required]

Options:
  -v, --var <list[str]>
  --allow-path <list[str]>
  --format [plain|human|json]  Result output format: plain, human, or json.
                               [default: human]
  --help                       Show this message and exit.
```

#### Examples (Syntax-Verified)

```bash
ustaad workflow preview --help
ustaad workflow preview --format json
```

#### Output & Exit Behavior

Writes structured results to `stdout` (supporting `--format` where listed above) and diagnostics to `stderr`. See [Command Reference](../command-reference.md) for the shared exit-code contract (`0..6`, `130`).

### `ustaad workflow run`

- **Status:** Active
- **Purpose:** Execute the `workflow.run` command.
- **Syntax:** `ustaad workflow run [OPTIONS] {target}`

#### Arguments & Options

```text
Usage: ustaad workflow run [OPTIONS] {target}

Arguments:
  target <str>  [required]

Options:
  -v, --var <list[str]>
  --allow-path <list[str]>
  --format [plain|human|json]  Result output format: plain, human, or json.
                               [default: human]
  --help                       Show this message and exit.
```

#### Examples (Syntax-Verified)

```bash
ustaad workflow run --help
ustaad workflow run --format json
```

#### Output & Exit Behavior

Writes structured results to `stdout` (supporting `--format` where listed above) and diagnostics to `stderr`. See [Command Reference](../command-reference.md) for the shared exit-code contract (`0..6`, `130`).

### `ustaad workflow show`

- **Status:** Active
- **Purpose:** Execute the `workflow.show` command.
- **Syntax:** `ustaad workflow show [OPTIONS] {target}`

#### Arguments & Options

```text
Usage: ustaad workflow show [OPTIONS] {target}

Arguments:
  target <str>  [required]

Options:
  --format [plain|human|json]  Result output format: plain, human, or json.
                               [default: human]
  --help                       Show this message and exit.
```

#### Examples (Syntax-Verified)

```bash
ustaad workflow show --help
ustaad workflow show --format json
```

#### Output & Exit Behavior

Writes structured results to `stdout` (supporting `--format` where listed above) and diagnostics to `stderr`. See [Command Reference](../command-reference.md) for the shared exit-code contract (`0..6`, `130`).

### `ustaad workflow validate`

- **Status:** Active
- **Purpose:** Execute the `workflow.validate` command.
- **Syntax:** `ustaad workflow validate [OPTIONS] {target}`

#### Arguments & Options

```text
Usage: ustaad workflow validate [OPTIONS] {target}

Arguments:
  target <str>  [required]

Options:
  -v, --var <list[str]>
  --allow-path <list[str]>
  --format [plain|human|json]  Result output format: plain, human, or json.
                               [default: human]
  --help                       Show this message and exit.
```

#### Examples (Syntax-Verified)

```bash
ustaad workflow validate --help
ustaad workflow validate --format json
```

#### Output & Exit Behavior

Writes structured results to `stdout` (supporting `--format` where listed above) and diagnostics to `stderr`. See [Command Reference](../command-reference.md) for the shared exit-code contract (`0..6`, `130`).

## Related Documentation

[Command Reference](../command-reference.md) · [Getting Started](../getting-started.md)
