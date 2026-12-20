<div align="center">

# USTAAD

**Your Everyday Developer Companion**

A lightweight, offline-first, cross-platform command-line toolkit that brings 19 focused developer utilities into one consistent, safety-first CLI.

[![CI](https://github.com/Himanshusekharsahoo/Ustaad/actions/workflows/ci.yml/badge.svg)](https://github.com/Himanshusekharsahoo/Ustaad/actions/workflows/ci.yml)
![Version](https://img.shields.io/badge/version-0.1.0-141617?labelColor=141617&color=C8FF00)
![Python](https://img.shields.io/badge/python-3.11%20%7C%203.12%20%7C%203.13-141617)
![Platforms](https://img.shields.io/badge/platforms-Windows%20%7C%20Linux%20%7C%20macOS-141617)
[![License: MIT](https://img.shields.io/badge/license-MIT-141617)](LICENSE)

[Installation](#installation) ·
[Quick Start and Usage](#quick-start-and-usage) ·
[Toolkit Catalog](#toolkit-catalog) ·
[Interactive Mode](#interactive-mode) ·
[Documentation](#documentation) ·
[Contributing](#contributing-and-security)

</div>

---

## Product Overview

Everyday software development involves dozens of small, routine tasks: formatting or querying JSON, inspecting CSV files, searching logs, checking Markdown links, summarizing repository activity, scanning for accidental secrets, hashing files, or previewing workspace cleanup. Switching between disconnected one-off scripts, platform-specific shell tricks, and web utilities slows down work and introduces unnecessary risk when handling local code or sensitive files.

USTAAD consolidates these utilities into a single, predictable command-line interface designed around local execution, explicit authorization, and non-destructive defaults.

| Scope | Summary |
|---|---|
| **Toolkit groups** | 19 categorized groups |
| **Registered commands** | 115 commands (`112` active, `3` intentionally disabled in `v0.1.0`) |
| **Interactive mode** | `ustaad interactive` (menu-driven terminal interface) |
| **Supported platforms** | Windows, Linux, and macOS (Python `3.11`, `3.12`, and `3.13`) |
| **License** | MIT |

---

## Installation

> **Distribution status (`v0.1.0`):** USTAAD is not yet published on PyPI, and GitHub Release binaries are not yet published. Install USTAAD from a source checkout of this repository in an isolated virtual environment. Installing dependencies requires network access unless a local wheelhouse is already present.

### Prerequisites

- **Python:** `3.11`, `3.12`, or `3.13`
- **Git:** Required to clone the repository

### Windows (PowerShell)

```powershell
git clone https://github.com/Himanshusekharsahoo/Ustaad.git
cd Ustaad
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install .
```

Verify installation:

```powershell
ustaad --version
ustaad --help
python -m ustaad --version
```

- If multiple Python versions are installed, select one with the Python Launcher (for example, `py -3.11 -m venv .venv`).
- If PowerShell blocks `Activate.ps1`, allow activation for the current session only (`Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass`) or run `.\.venv\Scripts\ustaad.exe` directly.

### Linux (Bash)

```bash
git clone https://github.com/Himanshusekharsahoo/Ustaad.git
cd Ustaad
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install .
```

Verify installation:

```bash
ustaad --version
ustaad --help
python -m ustaad --version
```

- On Debian or Ubuntu systems where `venv` is packaged separately, install `python3-venv` via your distribution package manager.
- Do not use `sudo pip install` or `--break-system-packages`; always install inside a user-owned virtual environment.

### macOS (Bash / Zsh)

```bash
git clone https://github.com/Himanshusekharsahoo/Ustaad.git
cd Ustaad
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install .
```

Verify installation:

```bash
ustaad --version
ustaad --help
python -m ustaad --version
```

### Contributors

For local development with linting, type checking, and test dependencies (`pip >= 25.1` required for `--group dev`):

```bash
python -m pip install -e . --group dev
```

For full installation, deactivation, uninstallation, and PATH troubleshooting, see [docs/installation.md](docs/installation.md).

---

## Quick Start and Usage

Every toolkit command follows a consistent structure:

```text
ustaad <toolkit> <command> [arguments] [options]
```

Inspect available toolkits, commands, and options at any level:

```bash
ustaad --version
ustaad --help
ustaad files --help
ustaad files find --help
```

You can also invoke USTAAD as a Python module:

```bash
python -m ustaad --help
```

---

## Key Features

- **Unified developer utilities:** 19 toolkit groups covering text, structured data, files, Git, diagnostics, scaffolding, and local workflows.
- **Offline-first operation:** Local toolkits run without network access or telemetry. The `api` toolkit is the intentional network-enabled exception when explicitly authorized.
- **Cross-platform support:** Consistent behavior across Windows, Linux, and macOS on Python `3.11–3.13`.
- **Safety-first filesystem operations:** Read-only by default, non-overwriting file outputs, protected-path guards, and symbolic-link and junction checks.
- **Read-only Git inspection:** Repository commands inspect status, branches, history, and staged changes without mutating Git state.
- **Structured output:** Supports human-readable (`human`), plain (`plain`), and machine-readable (`json`) output formats with `stdout`/`stderr` separation.
- **Standardized exit codes:** Predictable 8-code exit contract (`0`–`6`, `130`) for scripting and automation.
- **Guided interactive mode:** Terminal menu workflow (`ustaad interactive`) for exploring toolkits and reviewing executions.
- **Local secret-pattern detection:** Offline scanning for common secret patterns with redacted output.
- **Explicitly authorized HTTP operations:** Network requests in `ustaad api` require explicit `--network` authorization and support offline `--preview`.

---

## Toolkit Catalog

### Text, Data and Content

| Toolkit | CLI Group | Commands | Capabilities | Reference |
|---|---|---:|---|---|
| **Text** | `text` | 7 | Line-ending normalization, diff, literal replace, encoding, deduplication, search, and stats | [docs/toolkits/text.md](docs/toolkits/text.md) |
| **Markdown** | `md` | 5 | Structural linting, formatting cleanup, TOC generation, local link checks, and reading stats | [docs/toolkits/md.md](docs/toolkits/md.md) |
| **JSON** | `json` | 6 | Pretty-printing, minification, strict duplicate-key validation, structural diff, query, and stats | [docs/toolkits/json.md](docs/toolkits/json.md) |
| **CSV** | `csv` | 8 | Schema inspection, validation, column stats, filtering, sorting, deduplication, merge, and conversion | [docs/toolkits/csv.md](docs/toolkits/csv.md) |
| **Logs** | `logs` | 5 | Pattern analysis, error/fatal extraction, severity/timestamp filtering, stats, and literal search | [docs/toolkits/logs.md](docs/toolkits/logs.md) |

### Files and Workspace

| Toolkit | CLI Group | Commands | Capabilities | Reference |
|---|---|---:|---|---|
| **Files** | `files` | 13 | Recursive discovery, size analysis, metadata inspection, reports, diff, validation, checksums, manifests, duplicate detection, and reversible organize/rename/undo | [docs/toolkits/files.md](docs/toolkits/files.md) |
| **Cleanup** | `cleanup` | 5 | Read-only development cleanup scanning (`scan`, `preview`); `execute`, `history`, and `restore` are disabled in `v0.1.0` | [docs/toolkits/cleanup.md](docs/toolkits/cleanup.md) |
| **Snapshot** | `snapshot` | 5 | Bounded directory snapshots, tree rendering, non-overwriting export, comparison, and inspection | [docs/toolkits/snapshot.md](docs/toolkits/snapshot.md) |
| **Scaffold** | `scaffold` | 5 | Offline project generation from bundled templates with preview, confirmation, and validation | [docs/toolkits/scaffold.md](docs/toolkits/scaffold.md) |

### Development and Diagnostics

| Toolkit | CLI Group | Commands | Capabilities | Reference |
|---|---|---:|---|---|
| **Code** | `code` | 5 | Source line/comment statistics, language ranking, largest files, directory trees, and TODO markers | [docs/toolkits/code.md](docs/toolkits/code.md) |
| **Git** | `git` | 8 | Read-only status, overview, history, branches, staged review, large objects, contributors, and stats | [docs/toolkits/git.md](docs/toolkits/git.md) |
| **Project** | `project` | 5 | Static language/framework detection, layout inspection, dependency summary, health, and audit | [docs/toolkits/project.md](docs/toolkits/project.md) |
| **Environment** | `env` | 5 | Static Python environment checks, comparison, missing-tool detection, dependencies, and doctor | [docs/toolkits/env.md](docs/toolkits/env.md) |
| **Dependencies** | `deps` | 6 | Offline dependency tree, manifest comparison, conflict checks, license summary, unused, and outdated metadata | [docs/toolkits/deps.md](docs/toolkits/deps.md) |
| **Debug** | `debug` | 6 | Offline JWT decoding, regex testing, URL parsing, timestamp conversion, encoding, and header inspection | [docs/toolkits/debug.md](docs/toolkits/debug.md) |

### System, Security and Automation

| Toolkit | CLI Group | Commands | Capabilities | Reference |
|---|---|---:|---|---|
| **System** | `system` | 7 | Read-only OS, disk, memory, listening ports, bounded process summaries, allowlisted tools, and doctor | [docs/toolkits/system.md](docs/toolkits/system.md) |
| **Secrets** | `secrets` | 3 | Offline, redacted secret-pattern scanning for files, directories, and Git staged changes | [docs/toolkits/secrets.md](docs/toolkits/secrets.md) |
| **API** | `api` | 6 | Explicitly authorized, bounded HTTP request execution, assertions, health, compare, validate, and benchmark | [docs/toolkits/api.md](docs/toolkits/api.md) |
| **Workflow** | `workflow` | 5 | Offline discovery, validation, preview, and bounded execution of allowlisted USTAAD workflows | [docs/toolkits/workflow.md](docs/toolkits/workflow.md) |

---

## Practical Developer Workflows

All examples below use disposable workspace paths or read-only inspection commands.

```bash
# Validate JSON strictly (including duplicate-key checks) and format to a new file
ustaad json validate config.json
ustaad json format raw.json --output pretty.json

# Find files larger than 100KB recursively, sorted by size
ustaad files find . --recursive --type file --min-size 100KB --sort size --descending

# Extract error and fatal entries from a log file
ustaad logs errors app.log

# Summarize source code statistics as JSON
ustaad code stats . --format json

# Inspect Git repository status and overview (read-only, requires git on PATH)
ustaad git status
ustaad git overview

# Run static environment diagnostics
ustaad env doctor

# Scan for accidental secret patterns (matched values are redacted)
ustaad secrets scan .

# Preview development cleanup candidates (read-only)
ustaad cleanup scan .
ustaad cleanup preview .

# Launch guided interactive mode
ustaad interactive
```

---

## Interactive Mode

Launch the terminal menu interface with:

```bash
ustaad interactive
```

Interactive mode provides:

- **Guided terminal navigation:** Move with `Up`/`Down`/`Home`/`End`, select with `Enter`, go back with `Esc`, scroll overflowing views with `Page Up`/`Page Down`, quit with `Q`, or interrupt with `Ctrl+C`.
- **Toolkit and command selection:** Browse all 19 toolkit groups and their commands (disabled commands remain unavailable).
- **Argument entry and review:** Enter arguments and toggle options through prompts, then review the summary before confirming execution.
- **Result presentation:** View formatted results and exit status directly in the terminal, then repeat or return to the menu.
- **Terminal requirements:** `ustaad interactive` is a terminal UI (not a graphical desktop application) and requires both `stdin` and `stdout` to be attached to an interactive TTY.

---

## Output and Automation

Most toolkit commands accept `--format` with three output modes:

- `human` (default): Readable terminal output with automatic ANSI color suppression when `NO_COLOR` is set or output is piped.
- `plain`: Unstyled plain text output.
- `json`: Versioned JSON envelope written to `stdout` while diagnostics remain on `stderr`.

> Not every shared option (such as `--dry-run`, `--preview`, or `--output`) applies to every command. Check `ustaad <toolkit> <command> --help` for per-command options.

Illustrative JSON envelope structure (such as `ustaad text stats notes.txt --format json`):

```json
{
  "schema_version": "1.0",
  "command_id": "text.stats",
  "status": "success",
  "exit_code": 0,
  "summary": "success",
  "results": [{"item": "input", "state": "read", "effects": []}],
  "findings": [],
  "warnings": [],
  "errors": [],
  "skipped": [],
  "limitations": [],
  "data": {
    "total_lines": 2,
    "non_empty_lines": 2,
    "word_count": 4
  }
}
```

USTAAD uses a standardized 8-code exit contract (`0` success, `1` validation failure, `2` usage error, `3` input error, `4` safety refusal, `5` external failure, `6` partial failure, `130` user interrupted). See [docs/command-reference.md](docs/command-reference.md) for the complete exit-code contract.

---

## Platform Compatibility

The latest GitHub Actions CI run passed across all nine platform and Python combinations:

| Platform | Python 3.11 | Python 3.12 | Python 3.13 |
|---|---|---|---|
| **Windows** | Supported | Supported | Supported |
| **Linux** | Supported | Supported | Supported |
| **macOS** | Supported | Supported | Supported |

Individual filesystem and system capabilities depend on the host operating system and runtime environment (for example, file creation-timestamp availability on Linux or CPU frequency reporting on certain macOS environments).

---

## Privacy and Safety

USTAAD applies a conservative, fail-closed safety model:

- **Local execution by default:** Local toolkits run offline without telemetry. Network access is restricted to explicitly authorized `ustaad api` requests (`--network`).
- **Protected-path and boundary safeguards:** Operations targeting protected system paths or outside authorized roots are refused.
- **Bounded filesystem traversal:** Discovery and analysis commands enforce file, depth, and byte budgets.
- **Symbolic-link and junction protections:** Unsafe symbolic links, hard-linked regular files (`st_nlink != 1`), and Windows NTFS junctions are refused or flagged rather than blindly traversed.
- **Non-overwriting outputs:** File-writing commands (such as `json format`, `text normalize`, `md clean`, and `scaffold create`) refuse existing destination paths.
- **Read-only Git inspection:** `ustaad git` never modifies repository state.
- **Redacted secret-pattern reporting:** `ustaad secrets` masks matched secret material in output.

USTAAD reduces common operational mistakes but does not eliminate all risk of data loss, security vulnerabilities, or filesystem race conditions, and file-organizing or scaffolding commands do modify targets when explicitly invoked.

---

## Release Status and Known Limitations

- **Current version (`0.1.0`):** Initial release being prepared for publication; not yet published on PyPI or GitHub Releases.
- **Disabled Cleanup commands:** `ustaad cleanup execute`, `ustaad cleanup history`, and `ustaad cleanup restore` are intentionally disabled in `v0.1.0` and return `ExitCode.SAFETY_REFUSAL` (`4`). `cleanup scan` and `cleanup preview` remain available for read-only inspection.
- **Platform-dependent metadata:** Standard Linux Python `stat` does not expose file birth timestamps, so `--created-within` conservatively excludes entries lacking birth metadata and reports the limitation rather than substituting `st_ctime` or `mtime`. On macOS environments where `psutil.cpu_freq` is unavailable, `system info` reports `frequency_mhz` as `null`.
- **Scope boundary:** USTAAD is a practical developer CLI companion and is not intended to replace specialized security scanners, package managers, or system administration platforms.

See [docs/known-limitations.md](docs/known-limitations.md) for the full list of verified limitations.

---

## Documentation

| Guide | Description |
|---|---|
| [Getting Started](docs/getting-started.md) | Core design philosophy, entry points, output modes, and exit codes |
| [Installation Guide](docs/installation.md) | Platform-specific setup, deactivation, uninstallation, and PATH fixes |
| [Quick Start](docs/quick-start.md) | Practical everyday developer workflows |
| [Configuration](docs/configuration.md) | Layered TOML configuration, precedence, and safety constraints |
| [Command Reference](docs/command-reference.md) | Global options, interactive mode, shared options, exit codes, and toolkit index |
| [Troubleshooting](docs/troubleshooting.md) | Safe diagnosis and resolution for common setup and runtime issues |
| [Known Limitations](docs/known-limitations.md) | Platform differences, disabled features, and scope boundaries |
| [FAQ](docs/faq.md) | Answers to common questions |
| Toolkit References | Individual command references for all 19 toolkits under [`docs/toolkits/`](docs/toolkits/files.md) |

---

## Contributing and Security

- [CONTRIBUTING.md](CONTRIBUTING.md) — Development setup, coding standards, and verification commands
- [SECURITY.md](SECURITY.md) — Security principles and private vulnerability reporting
- [CHANGELOG.md](CHANGELOG.md) — Version history and notable changes
- [GitHub Issues](https://github.com/Himanshusekharsahoo/Ustaad/issues) — Bug reports and feature discussions

---

## License

MIT License — see [LICENSE](LICENSE).

<p align="center">
  <span style="color: red;"><strong><em>USTAAD — Your Everyday Developer Companion.</em></strong></span>
</p>
