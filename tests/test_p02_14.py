import tomllib
from pathlib import Path

from ustaad import __version__


def test_release_boundary():
    root = Path(__file__).resolve().parents[1]
    data = tomllib.loads((root / "pyproject.toml").read_text("utf8"))
    assert data["project"]["scripts"] == {"ustaad": "ustaad.cli:app"}
    assert __version__ == "0.1.0.dev0"
    assert not (root / "src/ustaad/core/journal.py").exists()
    assert "platformdirs>=4.14.10,<5" in data["project"]["dependencies"]
