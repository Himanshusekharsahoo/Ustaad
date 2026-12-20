# `scaffold` Toolkit

**Purpose:** Offline project scaffolding from bundled templates.
**Availability:** Active (`5` commands)

## Command Inventory

| Command | Status | Summary |
|---|---|---|
| [`ustaad scaffold create`](#ustaad-scaffold-create) | Active | Execute the `scaffold.create` command. |
| [`ustaad scaffold inspect`](#ustaad-scaffold-inspect) | Active | Execute the `scaffold.inspect` command. |
| [`ustaad scaffold list`](#ustaad-scaffold-list) | Active | Execute the `scaffold.list` command. |
| [`ustaad scaffold preview`](#ustaad-scaffold-preview) | Active | Execute the `scaffold.preview` command. |
| [`ustaad scaffold validate`](#ustaad-scaffold-validate) | Active | Execute the `scaffold.validate` command. |

## Toolkit Safety & Limitations

- Uses bundled offline templates only and never executes generated code.
- `scaffold create` requires explicit confirmation, refuses existing destinations, and cleans up only owned artifacts on failure.

## Command Reference

### `ustaad scaffold create`

- **Status:** Active
- **Purpose:** Execute the `scaffold.create` command.
- **Syntax:** `ustaad scaffold create [OPTIONS] {template}`

#### Arguments & Options

```text
Usage: ustaad scaffold create [OPTIONS] {template}

Arguments:
  template <str>  [required]

Options:
  -d, --destination <str>      [required]
  -v, --var <list[str]>
  --confirm
  --format [plain|human|json]  Result output format: plain, human, or json.
                               [default: human]
  --help                       Show this message and exit.
```

#### Examples (Syntax-Verified)

```bash
ustaad scaffold create --help
ustaad scaffold create --format json
```

#### Output & Exit Behavior

Writes structured results to `stdout` (supporting `--format` where listed above) and diagnostics to `stderr`. See [Command Reference](../command-reference.md) for the shared exit-code contract (`0..6`, `130`).

### `ustaad scaffold inspect`

- **Status:** Active
- **Purpose:** Execute the `scaffold.inspect` command.
- **Syntax:** `ustaad scaffold inspect [OPTIONS] {template}`

#### Arguments & Options

```text
Usage: ustaad scaffold inspect [OPTIONS] {template}

Arguments:
  template <str>  [required]

Options:
  --format [plain|human|json]  Result output format: plain, human, or json.
                               [default: human]
  --help                       Show this message and exit.
```

#### Examples (Syntax-Verified)

```bash
ustaad scaffold inspect --help
ustaad scaffold inspect --format json
```

#### Output & Exit Behavior

Writes structured results to `stdout` (supporting `--format` where listed above) and diagnostics to `stderr`. See [Command Reference](../command-reference.md) for the shared exit-code contract (`0..6`, `130`).

### `ustaad scaffold list`

- **Status:** Active
- **Purpose:** Execute the `scaffold.list` command.
- **Syntax:** `ustaad scaffold list [OPTIONS]`

#### Arguments & Options

```text
Usage: ustaad scaffold list [OPTIONS]

Options:
  --format [plain|human|json]  Result output format: plain, human, or json.
                               [default: human]
  --help                       Show this message and exit.
```

#### Examples (Syntax-Verified)

```bash
ustaad scaffold list --help
ustaad scaffold list --format json
```

#### Output & Exit Behavior

Writes structured results to `stdout` (supporting `--format` where listed above) and diagnostics to `stderr`. See [Command Reference](../command-reference.md) for the shared exit-code contract (`0..6`, `130`).

### `ustaad scaffold preview`

- **Status:** Active
- **Purpose:** Execute the `scaffold.preview` command.
- **Syntax:** `ustaad scaffold preview [OPTIONS] {template}`

#### Arguments & Options

```text
Usage: ustaad scaffold preview [OPTIONS] {template}

Arguments:
  template <str>  [required]

Options:
  -d, --destination <str>      [required]
  -v, --var <list[str]>
  --format [plain|human|json]  Result output format: plain, human, or json.
                               [default: human]
  --help                       Show this message and exit.
```

#### Examples (Syntax-Verified)

```bash
ustaad scaffold preview --help
ustaad scaffold preview --format json
```

#### Output & Exit Behavior

Writes structured results to `stdout` (supporting `--format` where listed above) and diagnostics to `stderr`. See [Command Reference](../command-reference.md) for the shared exit-code contract (`0..6`, `130`).

### `ustaad scaffold validate`

- **Status:** Active
- **Purpose:** Execute the `scaffold.validate` command.
- **Syntax:** `ustaad scaffold validate [OPTIONS] {target}`

#### Arguments & Options

```text
Usage: ustaad scaffold validate [OPTIONS] {target}

Arguments:
  target <str>  [required]

Options:
  --template <str>
  -v, --var <list[str]>
  --format [plain|human|json]  Result output format: plain, human, or json.
                               [default: human]
  --help                       Show this message and exit.
```

#### Examples (Syntax-Verified)

```bash
ustaad scaffold validate --help
ustaad scaffold validate --format json
```

#### Output & Exit Behavior

Writes structured results to `stdout` (supporting `--format` where listed above) and diagnostics to `stderr`. See [Command Reference](../command-reference.md) for the shared exit-code contract (`0..6`, `130`).

## Related Documentation

[Command Reference](../command-reference.md) · [Project Toolkit](project.md)
