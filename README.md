<div align="center">

# USTAAD

### Your Everyday Developer Companion

A lightweight, offline-first, cross-platform command-line toolkit built for everyday developer productivity.

[![CI](https://github.com/Himanshusekharsahoo/Ustaad/actions/workflows/ci.yml/badge.svg)](https://github.com/Himanshusekharsahoo/Ustaad/actions)
![Version](https://img.shields.io/badge/version-0.1.0-C8FF00)
![Python](https://img.shields.io/badge/Python-3.11%20%7C%203.12%20%7C%203.13-3776AB)
[![License](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
![Platform](https://img.shields.io/badge/platform-Windows%20%7C%20Linux%20%7C%20macOS-555555)

[Installation](#installation) · [Toolkits](#toolkits) · [Quick Start](#quick-start) · [Documentation](#documentation)

---

**19 Toolkits · 115 Registered Commands · 3 Operating Systems · 1 Unified CLI**

</div>

## Overview

USTAAD brings everyday developer utilities together into a single, consistent command-line experience.

From formatting JSON and analyzing logs to inspecting Git repositories, validating files, checking dependencies, detecting accidental secrets, and generating project scaffolds, USTAAD helps developers complete routine tasks without switching between disconnected tools.

Designed around local execution, predictable behavior, and explicit safety boundaries, USTAAD keeps developers in control of their files, workflows, and data.

## Why USTAAD?

- **One toolkit, one interface** — Access a broad collection of developer utilities through consistent command conventions.
- **Offline-first** — Perform local development tasks without cloud services, accounts, or API keys.
- **Cross-platform** — Work across Windows, Linux, and macOS.
- **Safety-first** — Inspect before modifying, protect sensitive paths, and require explicit authorization where applicable.
- **Automation-friendly** — Integrate structured JSON output and standardized exit codes into scripts and workflows.
- **Open source** — MIT-licensed and built with Python.

## Installation

### Requirements

- Python 3.11, 3.12, or 3.13
- Git for source installation
- pip

USTAAD v0.1.0 is not currently published on PyPI.

### Windows

Using PowerShell:

```powershell
git clone https://github.com/Himanshusekharsahoo/Ustaad.git
cd Ustaad

py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1

python -m pip install --upgrade pip
python -m pip install .
```

### Linux and macOS

```bash
git clone https://github.com/Himanshusekharsahoo/Ustaad.git
cd Ustaad

python3 -m venv .venv
source .venv/bin/activate

python -m pip install --upgrade pip
python -m pip install .
```

### Verify Installation

```bash
ustaad --version
ustaad --help
```

USTAAD can also be invoked as a Python module:

```bash
python -m ustaad --help
```

For detailed platform-specific instructions, wheel installation, and troubleshooting, see the [Installation Guide](docs/installation.md).

## Quick Start

Explore the available toolkits:

```bash
ustaad --help
```

Format a JSON document:

```bash
ustaad json format input.json --output formatted.json
```

Inspect source code statistics:

```bash
ustaad code stats . --format json
```

Find large files in a project:

```bash
ustaad files find . --recursive --type file --min-size 100KB --sort size --descending
```

Scan for development cleanup candidates without modifying files:

```bash
ustaad cleanup scan .
```

Explore commands through the interactive interface:

```bash
ustaad interactive
```

## Toolkits

USTAAD includes 19 focused toolkits containing 115 registered commands, alongside a guided interactive mode.

| Toolkit | Commands | Capabilities |
| :--- | ---: | :--- |
| [`api`](docs/toolkits/api.md) | 6 | Authorized HTTP requests and API testing |
| [`cleanup`](docs/toolkits/cleanup.md) | 5 | Development artifact discovery and cleanup previews |
| [`code`](docs/toolkits/code.md) | 5 | Source code statistics, structure, and TODO analysis |
| [`csv`](docs/toolkits/csv.md) | 8 | CSV inspection, validation, filtering, and conversion |
| [`debug`](docs/toolkits/debug.md) | 6 | JWT, regex, URL, timestamp, encoding, and header utilities |
| [`deps`](docs/toolkits/deps.md) | 6 | Dependency inspection, conflicts, and license analysis |
| [`env`](docs/toolkits/env.md) | 5 | Environment configuration and dependency diagnostics |
| [`files`](docs/toolkits/files.md) | 13 | File discovery, hashing, manifests, comparison, and organization |
| [`git`](docs/toolkits/git.md) | 8 | Read-only repository, branch, history, and staged-file inspection |
| [`json`](docs/toolkits/json.md) | 6 | JSON
