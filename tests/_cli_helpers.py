"""Shared subprocess executable resolution helpers for tests."""

from __future__ import annotations

import os
import sys
import sysconfig
from pathlib import Path


def python_executable() -> str:
    """Return an absolute path to the active Python interpreter.

    Uses ``os.path.abspath`` rather than ``Path.resolve()`` so virtual
    environment symlinks to a base interpreter are preserved.
    """
    return os.path.abspath(sys.executable)


def ustaad_executable() -> Path:
    """Locate the installed ``ustaad`` console script as an absolute path."""
    names = ("ustaad.exe", "ustaad") if os.name == "nt" else ("ustaad",)
    search_dirs = [
        Path(python_executable()).parent,
        Path(os.path.abspath(sysconfig.get_path("scripts"))),
    ]
    for directory in search_dirs:
        for name in names:
            candidate = directory / name
            if candidate.is_file():
                return candidate
    raise AssertionError(
        f"Installed ustaad script not found in {[str(d) for d in search_dirs]}"
    )
