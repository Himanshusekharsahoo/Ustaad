# USTAAD

**Your Everyday Developer Companion**

> **Status:** Pre-release (`0.1.0.dev0`). USTAAD is currently distributed via authorized local source checkouts or locally built wheel packages. It is not yet published on PyPI.

USTAAD is a lightweight, offline-first, cross-platform command-line toolkit for everyday developer tasks. It brings 19 focused utility toolkits (115 commands plus an interactive mode) into a single predictable, safety-first CLI.

---

## Why USTAAD?

Everyday development involves dozens of small, repetitive tasks—formatting or querying JSON, inspecting CSV files, analyzing logs, checking Markdown links, auditing project structure, scanning for accidental secrets, hashing files, or previewing workspace cleanup. Instead of juggling disparate one-off scripts or pasting sensitive data into web tools, USTAAD provides one consistent, local-first CLI with uniform exit codes, structured JSON or human-readable output, and strict filesystem safety guards.

### Who Is It For?

- Software developers who prefer fast, scriptable, offline-capable terminal tools.
- Engineers working across Windows, Linux, and macOS who want consistent CLI behavior.
- Teams that need read-only inspection by default and explicit safeguards before any file or network operation.

---

## Key Capabilities

- **Offline-first by default:** All local file, code, text, log, CSV, JSON, Markdown, Git, dependency, environment, secrets, scaffold, snapshot, and workflow tools run locally with zero telemetry. (The `api` toolkit is the explicit exception when making authorized HTTP requests.)
- **Safety-first filesystem operations:** Read-only by default, non-overwriting file outputs (`--output` refuses existing destinations), symbolic-link and junction protection, protected-path guards, and explicit confirmation requirements for mutations.
- **Consistent output and exit contracts:** Supports `human`, `plain`, and `json` output formats with clean `stdout`/`stderr` separation and a standardized 8-code exit contract (`0`–`6`, `130`).
- **Guided interactive mode:** Launch `ustaad interactive` for menu-driven exploration of supported workflows.

---

## Toolkit Overview

USTAAD organizes **115 registered commands** into **19 toolkit groups**, plus **`interactive`**:

| Toolkit | Commands | Purpose | Reference |
|---|---:|---|---|
| `api` | 6 | Explicitly authorized, bounded HTTP API testing | [docs/toolkits/api.md](docs/toolkits/api.md) |
| `cleanup` | 5 | Read-only development cleanup scanning and preview | [docs/toolkits/cleanup.md](docs/toolkits/cleanup.md) |
| `code` | 5 | Offline source code statistics, trees, and TODO markers | [docs/toolkits/code.md](docs/toolkits/code.md) |
| `csv` | 8 | Safe CSV inspection, validation, filtering, and conversion | [docs/toolkits/csv.md](docs/toolkits/csv.md) |
| `debug` | 6 | Offline JWT, regex, URL, timestamp, encoding, and header tools | [docs/toolkits/debug.md](docs/toolkits/debug.md) |
| `deps` | 6 | Offline dependency tree, conflict, and license analysis | [docs/toolkits/deps.md](docs/toolkits/deps.md) |
| `env` | 5 | Static environment and dependency diagnostics | [docs/toolkits/env.md](docs/toolkits/env.md) |
| `files` | 13 | Discovery, hashing, manifests, diff, validation, and safe file ops | [docs/toolkits/files.md](docs/toolkits/files.md) |
| `git` | 8 | Read-only Git repository status, history, and branch inspection | [docs/toolkits/git.md](docs/toolkits/git.md) |
| `json` | 6 | Safe JSON formatting, minification, validation, diff, and query | [docs/toolkits/json.md](docs/toolkits/json.md) |
| `logs` | 5 | Read-only log analysis, filtering, error extraction, and search | [docs/toolkits/logs.md](docs/toolkits/logs.md) |
| `md` | 5 | Markdown linting, cleaning, TOC generation, and link checks | [docs/toolkits/md.md](docs/toolkits/md.md) |
| `project` | 5 | Static project detection, structure, health, and auditing | [docs/toolkits/project.md](docs/toolkits/project.md) |
| `scaffold` | 5 | Offline project generation from bundled templates | [docs/toolkits/scaffold.md](docs/toolkits/scaffold.md) |
| `secrets` | 3 | Offline, redacted secret-pattern scanning | [docs/toolkits/secrets.md](docs/toolkits/secrets.md) |
| `snapshot` | 5 | Bounded directory snapshots, trees, exports, and comparisons | [docs/toolkits/snapshot.md](docs/toolkits/snapshot.md) |
| `system` | 7 | Read-only OS, disk, memory, process, port, and tool diagnostics | [docs/toolkits/system.md](docs/toolkits/system.md) |
| `text` | 7 | Safe text normalization, diff, search, encoding, and stats | [docs/toolkits/text.md](docs/toolkits/text.md) |
| `workflow` | 5 | Offline validation, preview, and execution of local workflows | [docs/toolkits/workflow.md](docs/toolkits/workflow.md) |

---

## Supported Platforms & Python Versions

- **Operating systems:** Windows, Linux, and macOS
- **Python versions:** Python `3.11`, `3.12`, and `3.13`

---

## Installation Overview

Create and activate a virtual environment, then install USTAAD from an authorized local source checkout or a locally built wheel. See [docs/installation.md](docs/installation.md) for full Windows (PowerShell), Linux, and macOS instructions.

```bash
python -m venv .venv
# Activate .venv for your OS, then:
python -m pip install --upgrade pip
python -m pip install -e .
```

Verify the installation:

```bash
ustaad --version
ustaad --help
python -m ustaad --version
```

---

## Basic Usage & Examples

```bash
# Explore all toolkits and global options
ustaad --help

# Find files larger than 100KB recursively, sorted by size
ustaad files find . --recursive --type file --min-size 100KB --sort size --descending

# Format a JSON file into a new non-existing output file
ustaad json format input.json --output formatted.json

# Summarize source code statistics in JSON format
ustaad code stats . --format json

# Preview development cleanup candidates (read-only)
ustaad cleanup scan .

# Launch guided interactive mode
ustaad interactive
```

---

## Documentation

- [Getting Started](docs/getting-started.md) — Core concepts, output modes, and safety model
- [Installation Guide](docs/installation.md) — Windows, Linux, and macOS setup instructions
- [Quick Start](docs/quick-start.md) — Practical everyday workflows
- [Configuration](docs/configuration.md) — TOML configuration layers, precedence, and limits
- [Command Reference](docs/command-reference.md) — Global options, exit codes, and toolkit index
- [Troubleshooting](docs/troubleshooting.md) — Common setup and runtime issues
- [Known Limitations](docs/known-limitations.md) — Platform differences and disabled features
- [FAQ](docs/faq.md) — Frequently asked questions
- [Toolkit References](docs/toolkits/files.md) — Per-toolkit documentation under `docs/toolkits/`

---

## License

MIT License — see [LICENSE](LICENSE).
