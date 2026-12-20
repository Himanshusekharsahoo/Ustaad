# `cleanup` Toolkit

**Purpose:** Read-only development cleanup planning.
**Availability:** Partially active (`2` active read-only commands: `scan`, `preview`; `3` disabled: `execute`, `history`, `restore`)

## Command Inventory

| Command | Status | Summary |
|---|---|---|
| [`ustaad cleanup execute`](#ustaad-cleanup-execute) | Disabled | Disabled pending transaction safety acceptance. |
| [`ustaad cleanup history`](#ustaad-cleanup-history) | Disabled | Disabled until isolated Cleanup history is available. |
| [`ustaad cleanup preview`](#ustaad-cleanup-preview) | Active | Execute the `cleanup.preview` command. |
| [`ustaad cleanup restore`](#ustaad-cleanup-restore) | Disabled | Disabled pending restoration and recovery safety acceptance. |
| [`ustaad cleanup scan`](#ustaad-cleanup-scan) | Active | Execute the `cleanup.scan` command. |

## Toolkit Safety & Limitations

- `cleanup scan` and `cleanup preview` are strictly read-only.
- `cleanup execute`, `cleanup history`, and `cleanup restore` remain disabled pending transaction and recovery acceptance.
- No permanent deletion or guaranteed storage reclamation claims.

## Command Reference

### `ustaad cleanup execute`

- **Status:** Disabled (returns `ExitCode.SAFETY_REFUSAL` / `4`)
- **Purpose:** Disabled pending transaction safety acceptance.
- **Syntax:** `ustaad cleanup execute [OPTIONS] [target]`

#### Arguments & Options

```text
Usage: ustaad cleanup execute [OPTIONS] [target]

  Disabled pending transaction safety acceptance.

Arguments:
  target <str>  [default: .]

Options:
  --confirm                    Execution remains disabled even with
                               confirmation.
  --format [plain|human|json]  Result output format: plain, human, or json.
                               [default: human]
  --help                       Show this message and exit.
```

#### Examples (Syntax-Verified)

```bash
# Disabled in 0.1.0.dev0 (returns ExitCode.SAFETY_REFUSAL = 4)
ustaad cleanup execute --help
```

#### Output & Exit Behavior

This command is intentionally disabled in `0.1.0.dev0` and refuses execution with `ExitCode.SAFETY_REFUSAL` (`4`).

### `ustaad cleanup history`

- **Status:** Disabled (returns `ExitCode.SAFETY_REFUSAL` / `4`)
- **Purpose:** Disabled until isolated Cleanup history is available.
- **Syntax:** `ustaad cleanup history [OPTIONS]`

#### Arguments & Options

```text
Usage: ustaad cleanup history [OPTIONS]

  Disabled until isolated Cleanup history is available.

Options:
  --limit <int range>          [default: 50; x>=1]
  --format [plain|human|json]  Result output format: plain, human, or json.
                               [default: human]
  --help                       Show this message and exit.
```

#### Examples (Syntax-Verified)

```bash
# Disabled in 0.1.0.dev0 (returns ExitCode.SAFETY_REFUSAL = 4)
ustaad cleanup history --help
```

#### Output & Exit Behavior

This command is intentionally disabled in `0.1.0.dev0` and refuses execution with `ExitCode.SAFETY_REFUSAL` (`4`).

### `ustaad cleanup preview`

- **Status:** Active
- **Purpose:** Execute the `cleanup.preview` command.
- **Syntax:** `ustaad cleanup preview [OPTIONS] [target]`

#### Arguments & Options

```text
Usage: ustaad cleanup preview [OPTIONS] [target]

Arguments:
  target <str>  [default: .]

Options:
  --category <str>
  --risk <str>
  --include-dependencies
  --include-virtualenv
  --select <list[str]>
  --limit <int range>     [default: 500; x>=1]
  --format <str>          [default: human]
  --help                  Show this message and exit.
```

#### Examples (Syntax-Verified)

```bash
ustaad cleanup preview --help
ustaad cleanup preview --format json
```

#### Output & Exit Behavior

Writes structured results to `stdout` (supporting `--format` where listed above) and diagnostics to `stderr`. See [Command Reference](../command-reference.md) for the shared exit-code contract (`0..6`, `130`).

### `ustaad cleanup restore`

- **Status:** Disabled (returns `ExitCode.SAFETY_REFUSAL` / `4`)
- **Purpose:** Disabled pending restoration and recovery safety acceptance.
- **Syntax:** `ustaad cleanup restore [OPTIONS] [transaction_id]`

#### Arguments & Options

```text
Usage: ustaad cleanup restore [OPTIONS] [transaction_id]

  Disabled pending restoration and recovery safety acceptance.

Arguments:
  transaction_id <str>

Options:
  --confirm                    Restoration remains disabled even with
                               confirmation.
  --format [plain|human|json]  Result output format: plain, human, or json.
                               [default: human]
  --help                       Show this message and exit.
```

#### Examples (Syntax-Verified)

```bash
# Disabled in 0.1.0.dev0 (returns ExitCode.SAFETY_REFUSAL = 4)
ustaad cleanup restore --help
```

#### Output & Exit Behavior

This command is intentionally disabled in `0.1.0.dev0` and refuses execution with `ExitCode.SAFETY_REFUSAL` (`4`).

### `ustaad cleanup scan`

- **Status:** Active
- **Purpose:** Execute the `cleanup.scan` command.
- **Syntax:** `ustaad cleanup scan [OPTIONS] [target]`

#### Arguments & Options

```text
Usage: ustaad cleanup scan [OPTIONS] [target]

Arguments:
  target <str>  [default: .]

Options:
  --category <str>
  --risk <str>
  --include-dependencies
  --include-virtualenv
  --limit <int range>     [default: 500; x>=1]
  --format <str>          [default: human]
  --help                  Show this message and exit.
```

#### Examples (Syntax-Verified)

```bash
ustaad cleanup scan --help
ustaad cleanup scan --format json
```

#### Output & Exit Behavior

Writes structured results to `stdout` (supporting `--format` where listed above) and diagnostics to `stderr`. See [Command Reference](../command-reference.md) for the shared exit-code contract (`0..6`, `130`).

## Related Documentation

[Command Reference](../command-reference.md) · [Known Limitations](../known-limitations.md)
