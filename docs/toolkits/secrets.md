# `secrets` Toolkit

**Purpose:** Offline, redacted secret-pattern inspection.
**Availability:** Active (`3` read-only commands)

## Command Inventory

| Command | Status | Summary |
|---|---|---|
| [`ustaad secrets report`](#ustaad-secrets-report) | Active | Execute the `secrets.report` command. |
| [`ustaad secrets scan`](#ustaad-secrets-scan) | Active | Execute the `secrets.scan` command. |
| [`ustaad secrets staged`](#ustaad-secrets-staged) | Active | Execute the `secrets.staged` command. |

## Toolkit Safety & Limitations

- Offline and read-only; matched secret material is always redacted in output.

## Command Reference

### `ustaad secrets report`

- **Status:** Active
- **Purpose:** Execute the `secrets.report` command.
- **Syntax:** `ustaad secrets report [OPTIONS] [target]`

#### Arguments & Options

```text
Usage: ustaad secrets report [OPTIONS] [target]

Arguments:
  target <str>  [default: .]

Options:
  --staged
  -o, --output <str>
  --preview
  --format [plain|human|json]  Result output format: plain, human, or json.
                               [default: human]
  --help                       Show this message and exit.
```

#### Examples (Syntax-Verified)

```bash
ustaad secrets report --help
ustaad secrets report --format json
```

#### Output & Exit Behavior

Writes structured results to `stdout` (supporting `--format` where listed above) and diagnostics to `stderr`. See [Command Reference](../command-reference.md) for the shared exit-code contract (`0..6`, `130`).

### `ustaad secrets scan`

- **Status:** Active
- **Purpose:** Execute the `secrets.scan` command.
- **Syntax:** `ustaad secrets scan [OPTIONS] [target]`

#### Arguments & Options

```text
Usage: ustaad secrets scan [OPTIONS] [target]

Arguments:
  target <str>  [default: .]

Options:
  --include <list[str]>
  --exclude <list[str]>
  --format [plain|human|json]  Result output format: plain, human, or json.
                               [default: human]
  --help                       Show this message and exit.
```

#### Examples (Syntax-Verified)

```bash
ustaad secrets scan --help
ustaad secrets scan --format json
```

#### Output & Exit Behavior

Writes structured results to `stdout` (supporting `--format` where listed above) and diagnostics to `stderr`. See [Command Reference](../command-reference.md) for the shared exit-code contract (`0..6`, `130`).

### `ustaad secrets staged`

- **Status:** Active
- **Purpose:** Execute the `secrets.staged` command.
- **Syntax:** `ustaad secrets staged [OPTIONS] [target]`

#### Arguments & Options

```text
Usage: ustaad secrets staged [OPTIONS] [target]

Arguments:
  target <str>  [default: .]

Options:
  --format [plain|human|json]  Result output format: plain, human, or json.
                               [default: human]
  --help                       Show this message and exit.
```

#### Examples (Syntax-Verified)

```bash
ustaad secrets staged --help
ustaad secrets staged --format json
```

#### Output & Exit Behavior

Writes structured results to `stdout` (supporting `--format` where listed above) and diagnostics to `stderr`. See [Command Reference](../command-reference.md) for the shared exit-code contract (`0..6`, `130`).

## Related Documentation

[Command Reference](../command-reference.md) · [Security Policy](../../SECURITY.md)
