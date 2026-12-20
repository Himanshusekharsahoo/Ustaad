"""Package version and metadata consistency tests."""

from __future__ import annotations

import importlib.metadata
import re
import subprocess
from pathlib import Path

from tests._cli_helpers import python_executable

import ustaad


def test_package_version_present_and_pep440() -> None:
    """Package exposes a valid PEP 440 __version__ string."""
    assert isinstance(ustaad.__version__, str)
    assert ustaad.__version__ == "0.1.0.dev0"
    assert re.match(r"^\d+\.\d+\.\d+(\.dev\d+)?$", ustaad.__version__)


def test_installed_metadata_matches_module_version() -> None:
    """Installed distribution metadata matches ustaad.__version__."""
    dist_version = importlib.metadata.version("ustaad")
    assert dist_version == ustaad.__version__


def test_import_has_no_cli_or_workspace_side_effects(tmp_path: Path) -> None:
    """Importing ustaad outside the repo does not start the CLI or create files."""
    proc = subprocess.run(
        [python_executable(), "-c", "import ustaad; print(ustaad.__version__)"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert proc.returncode == 0
    assert proc.stdout.strip() == ustaad.__version__
    assert proc.stderr == ""
    assert list(tmp_path.iterdir()) == []
