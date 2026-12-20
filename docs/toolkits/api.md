# `api` Toolkit

**Purpose:** Explicitly authorized, bounded HTTP API testing.
**Availability:** Active (`6` commands; network requests require `--network` authorization)

## Command Inventory

| Command | Status | Summary |
|---|---|---|
| [`ustaad api benchmark`](#ustaad-api-benchmark) | Active | Execute the `api.benchmark` command. |
| [`ustaad api compare`](#ustaad-api-compare) | Active | Execute the `api.compare` command. |
| [`ustaad api health`](#ustaad-api-health) | Active | Execute the `api.health` command. |
| [`ustaad api request`](#ustaad-api-request) | Active | Execute the `api.request` command. |
| [`ustaad api test`](#ustaad-api-test) | Active | Execute the `api.test` command. |
| [`ustaad api validate`](#ustaad-api-validate) | Active | Execute the `api.validate` command. |

## Toolkit Safety & Limitations

- Network requests are never automatic; `--network` (and `--allow-host` where supported) is required for live requests.
- Use `--preview` to inspect requests offline without network access.
- Bounded timeouts and payload limits apply.

## Command Reference

### `ustaad api benchmark`

- **Status:** Active
- **Purpose:** Execute the `api.benchmark` command.
- **Syntax:** `ustaad api benchmark [OPTIONS] {target}`

#### Arguments & Options

```text
Usage: ustaad api benchmark [OPTIONS] {target}

Arguments:
  target <str>  [required]

Options:
  --method <str>               [default: GET]
  --count <int range>          [default: 5; 1<=x<=100]
  --concurrency <int range>    [default: 1; 1<=x<=4]
  --timeout <float range>      [default: 10.0; 0.1<=x<=30.0]
  --network
  --allow-host <list[str]>
  --preview
  --format [plain|human|json]  Result output format: plain, human, or json.
                               [default: human]
  --help                       Show this message and exit.
```

#### Examples (Syntax-Verified)

```bash
ustaad api benchmark --help
ustaad api benchmark https://example.com --preview
```

#### Output & Exit Behavior

Writes structured results to `stdout` (supporting `--format` where listed above) and diagnostics to `stderr`. See [Command Reference](../command-reference.md) for the shared exit-code contract (`0..6`, `130`).

### `ustaad api compare`

- **Status:** Active
- **Purpose:** Execute the `api.compare` command.
- **Syntax:** `ustaad api compare [OPTIONS] {target}`

#### Arguments & Options

```text
Usage: ustaad api compare [OPTIONS] {target}

Arguments:
  target <str>  [required]

Options:
  --other <str>                [required]
  --network
  --allow-host <list[str]>
  --preview
  --format [plain|human|json]  Result output format: plain, human, or json.
                               [default: human]
  --help                       Show this message and exit.
```

#### Examples (Syntax-Verified)

```bash
ustaad api compare --help
ustaad api compare https://example.com --preview
```

#### Output & Exit Behavior

Writes structured results to `stdout` (supporting `--format` where listed above) and diagnostics to `stderr`. See [Command Reference](../command-reference.md) for the shared exit-code contract (`0..6`, `130`).

### `ustaad api health`

- **Status:** Active
- **Purpose:** Execute the `api.health` command.
- **Syntax:** `ustaad api health [OPTIONS] {target}`

#### Arguments & Options

```text
Usage: ustaad api health [OPTIONS] {target}

Arguments:
  target <str>  [required]

Options:
  --endpoint <list[str]>
  --expected-status <int range>  [100<=x<=599]
  --assert-json <str>            JSON response assertions.
  --timeout <float range>        [default: 10.0; 0.1<=x<=30.0]
  --network
  --allow-host <list[str]>
  --preview
  --format [plain|human|json]    Result output format: plain, human, or json.
                                 [default: human]
  --help                         Show this message and exit.
```

#### Examples (Syntax-Verified)

```bash
ustaad api health --help
ustaad api health https://example.com --preview
```

#### Output & Exit Behavior

Writes structured results to `stdout` (supporting `--format` where listed above) and diagnostics to `stderr`. See [Command Reference](../command-reference.md) for the shared exit-code contract (`0..6`, `130`).

### `ustaad api request`

- **Status:** Active
- **Purpose:** Execute the `api.request` command.
- **Syntax:** `ustaad api request [OPTIONS] {target}`

#### Arguments & Options

```text
Usage: ustaad api request [OPTIONS] {target}

Arguments:
  target <str>  [required]

Options:
  --method <str>               [default: GET]
  --header <list[str]>
  --query <list[str]>
  --bearer <str>
  --basic-user <str>
  --basic-password <str>
  --body <str>
  --json-body <str>
  --body-file <str>
  --timeout <float range>      [default: 10.0; 0.1<=x<=30.0]
  --confirm
  --network
  --allow-host <list[str]>
  --preview
  --format [plain|human|json]  Result output format: plain, human, or json.
                               [default: human]
  --help                       Show this message and exit.
```

#### Examples (Syntax-Verified)

```bash
ustaad api request --help
ustaad api request https://example.com --preview
```

#### Output & Exit Behavior

Writes structured results to `stdout` (supporting `--format` where listed above) and diagnostics to `stderr`. See [Command Reference](../command-reference.md) for the shared exit-code contract (`0..6`, `130`).

### `ustaad api test`

- **Status:** Active
- **Purpose:** Execute the `api.test` command.
- **Syntax:** `ustaad api test [OPTIONS] {target}`

#### Arguments & Options

```text
Usage: ustaad api test [OPTIONS] {target}

Arguments:
  target <str>  Authorized JSON test definition file.  [required]

Options:
  --confirm
  --network
  --allow-host <list[str]>
  --preview
  --format [plain|human|json]  Result output format: plain, human, or json.
                               [default: human]
  --help                       Show this message and exit.
```

#### Examples (Syntax-Verified)

```bash
ustaad api test --help
ustaad api test https://example.com --preview
```

#### Output & Exit Behavior

Writes structured results to `stdout` (supporting `--format` where listed above) and diagnostics to `stderr`. See [Command Reference](../command-reference.md) for the shared exit-code contract (`0..6`, `130`).

### `ustaad api validate`

- **Status:** Active
- **Purpose:** Execute the `api.validate` command.
- **Syntax:** `ustaad api validate [OPTIONS] {target}`

#### Arguments & Options

```text
Usage: ustaad api validate [OPTIONS] {target}

Arguments:
  target <str>  [required]

Options:
  --schema <str>
  --schema-file <str>
  --network
  --allow-host <list[str]>
  --preview
  --format [plain|human|json]  Result output format: plain, human, or json.
                               [default: human]
  --help                       Show this message and exit.
```

#### Examples (Syntax-Verified)

```bash
ustaad api validate --help
ustaad api validate https://example.com --preview
```

#### Output & Exit Behavior

Writes structured results to `stdout` (supporting `--format` where listed above) and diagnostics to `stderr`. See [Command Reference](../command-reference.md) for the shared exit-code contract (`0..6`, `130`).

## Related Documentation

[Command Reference](../command-reference.md) · [Known Limitations](../known-limitations.md)
