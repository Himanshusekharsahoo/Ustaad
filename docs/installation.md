# Installation Guide

USTAAD (`0.1.0`) is currently in initial release. It is **not published on PyPI** and is distributed through GitHub Releases when release assets are available. Install it inside an isolated virtual environment using one of the supported local methods below.

## Installation Methods Overview

1. **Local wheel installation (end-user):** Install from a locally available `.whl` file.
2. **Authorized local source installation:** Install in editable or standard mode from an authorized local source checkout.
3. **Development installation:** Install from an authorized local source checkout with development dependencies (`--group dev`).
4. **Future public distribution:** Public PyPI installation (`pip install ustaad`) is planned for a future release and is **not available today**.

> **Dependency Note:** Installing USTAAD requires access to its runtime dependencies (`typer`, `rich`, `platformdirs`, `psutil`, `httpx`) from a package index or a local wheelhouse. Once installed, USTAAD runs offline except for explicitly authorized `ustaad api` requests.

---

## Windows (PowerShell)

Follow this section for Windows using PowerShell.

### 1. Prerequisites and Python Version Verification

USTAAD requires Python `3.11`, `3.12`, or `3.13`. Verify your Python installation:

```powershell
python --version
```

If multiple Python versions are installed, you can use the Windows Python Launcher (`py`) to select a specific version:

```powershell
py -3.12 --version
```

### 2. Create and Activate a Virtual Environment

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
```

*(If using the `py` launcher: `py -3.12 -m venv .venv`.)*

### 3A. Install from a Locally Available Wheel

```powershell
python -m pip install path\to\ustaad-0.1.0-py3-none-any.whl
```

### 3B. Install from an Authorized Local Source Checkout

Run from the repository root:

```powershell
# Standard or editable install
python -m pip install -e .

# Development install (includes Ruff, Pyright, Pytest, build; requires pip 25.1+)
python -m pip install -e . --group dev
```

### 4. Verify Installation

```powershell
ustaad --version
ustaad --help
python -m ustaad --version
```

### 5. Deactivate or Uninstall

```powershell
# Uninstall USTAAD from the active virtual environment
python -m pip uninstall ustaad

# Deactivate the virtual environment
deactivate
```

### Windows Troubleshooting

- **PowerShell execution policy blocks `Activate.ps1`:** Activate for the current PowerShell session only without weakening system-wide policy:
  ```powershell
  Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
  .\.venv\Scripts\Activate.ps1
  ```
  Alternatively, invoke the virtual environment directly without activating: `.\.venv\Scripts\python.exe -m ustaad --help` or `.\.venv\Scripts\ustaad.exe --help`.
- **`ustaad` not found on `PATH`:** Confirm `.venv` is activated, or run `.\.venv\Scripts\ustaad.exe`.

---

## Linux (POSIX Shell)

Follow this section for Linux using `bash`, `sh`, or another POSIX-compatible shell.

### 1. Prerequisites and Python Version Verification

USTAAD requires Python `3.11`, `3.12`, or `3.13` with `venv` support. Verify your Python installation:

```bash
python3 --version
python3 -m venv --help >/dev/null
```

*(On Debian/Ubuntu systems, if `venv` is missing, install the distribution's `python3-venv` package via your OS package manager.)*

### 2. Create and Activate a Virtual Environment

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
```

### 3A. Install from a Locally Available Wheel

```bash
python -m pip install /path/to/ustaad-0.1.0-py3-none-any.whl
```

### 3B. Install from an Authorized Local Source Checkout

Run from the repository root:

```bash
# Editable install
python -m pip install -e .

# Development install (includes Ruff, Pyright, Pytest, build; requires pip 25.1+)
python -m pip install -e . --group dev
```

### 4. Verify Installation

```bash
ustaad --version
ustaad --help
python -m ustaad --version
```

### 5. Deactivate or Uninstall

```bash
python -m pip uninstall ustaad
deactivate
```

### Linux Troubleshooting

- **`externally-managed-environment` error (PEP 668):** Do **not** use `sudo pip` or `--break-system-packages`. Always create and activate a `.venv` virtual environment as shown above.
- **Permission denied:** Never install into system Python directories with `sudo`. Use a user-owned `.venv`.
- **`ustaad` not found on `PATH`:** Confirm `.venv` is activated (`which ustaad`), or invoke `.venv/bin/ustaad` or `.venv/bin/python -m ustaad`.

---

## macOS (zsh / bash)

Follow this section for macOS using `zsh` (default) or `bash`.

### 1. Prerequisites and Python Version Verification

USTAAD requires Python `3.11`, `3.12`, or `3.13` (for example via the official python.org macOS installer, Xcode Command Line Tools, or an optional package manager). Verify your Python installation:

```bash
python3 --version
```

### 2. Create and Activate a Virtual Environment

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
```

### 3A. Install from a Locally Available Wheel

```bash
python -m pip install /path/to/ustaad-0.1.0-py3-none-any.whl
```

### 3B. Install from an Authorized Local Source Checkout

Run from the repository root:

```bash
# Editable install
python -m pip install -e .

# Development install (includes Ruff, Pyright, Pytest, build; requires pip 25.1+)
python -m pip install -e . --group dev
```

### 4. Verify Installation

```bash
ustaad --version
ustaad --help
python -m ustaad --version
```

### 5. Deactivate or Uninstall

```bash
python -m pip uninstall ustaad
deactivate
```

### macOS Troubleshooting

- **`ustaad` not found on `PATH`:** Confirm `.venv` is activated (`which ustaad`), or invoke `.venv/bin/ustaad` or `.venv/bin/python -m ustaad`.
- **Permission errors:** Always install inside `.venv` rather than modifying system Python frameworks.
