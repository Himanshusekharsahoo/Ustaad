# Contributing to USTAAD

Thank you for your interest in contributing to USTAAD.

## Development Environment Setup

USTAAD targets Python `3.11`, `3.12`, and `3.13` across Windows, Linux, and macOS.

1. Create and activate an isolated virtual environment (`.venv`):

   **Windows (PowerShell):**
   ```powershell
   python -m venv .venv
   .\.venv\Scripts\Activate.ps1
   python -m pip install --upgrade pip
   python -m pip install -e . --group dev
   ```

   **Linux / macOS (POSIX shell):**
   ```bash
   python3 -m venv .venv
   source .venv/bin/activate
   python -m pip install --upgrade pip
   python -m pip install -e . --group dev
   ```

## Coding Standards

- Format and lint with `ruff` (`target-version = "py311"`, 88-character line length, double quotes).
- Maintain strict static typing verified by `pyright` (`typeCheckingMode = "strict"`).
- Keep CLI presentation thin in `src/ustaad/cli.py` and `src/ustaad/commands/`; keep business logic in `src/ustaad/utilities/` and shared safety primitives in `src/ustaad/core/`.
- Preserve existing safety guarantees: read-only defaults, explicit authorization, link/junction checks, and non-overwriting outputs.
- Follow `.editorconfig` conventions (UTF-8, LF line endings, 4-space indentation for Python).

## Verification Commands

Run quality checks from the activated virtual environment before submitting changes:

```bash
python -m pip check
ruff check .
ruff format --check .
pyright
python -m pytest --cov=ustaad --cov-branch --cov-report=term-missing
python -m build
```

## Dependency Policy

USTAAD intentionally keeps runtime dependencies minimal (`typer`, `rich`, `platformdirs`, `psutil`, `httpx`). Do not add or upgrade dependencies without verifying Python `3.11–3.13` compatibility, cross-platform wheel availability, MIT license compatibility, and maintainer approval.
