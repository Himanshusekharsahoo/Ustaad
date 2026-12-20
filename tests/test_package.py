"""Packaging build, artifact inspection, and clean-venv install tests."""

from __future__ import annotations

import os
import subprocess
import sys
import tarfile
import venv
import zipfile
from pathlib import Path

import pytest

import ustaad

REPO_ROOT = Path(__file__).resolve().parent.parent


def _venv_paths(venv_dir: Path) -> tuple[Path, Path]:
    """Return (python_exe, ustaad_exe) inside a created virtual environment."""
    bin_dir = venv_dir / ("Scripts" if sys.platform == "win32" else "bin")
    py_exe = next(
        (bin_dir / n for n in ("python.exe", "python") if (bin_dir / n).is_file()),
        bin_dir / ("python.exe" if sys.platform == "win32" else "python"),
    )
    cli_exe = next(
        (bin_dir / n for n in ("ustaad.exe", "ustaad") if (bin_dir / n).is_file()),
        bin_dir / ("ustaad.exe" if sys.platform == "win32" else "ustaad"),
    )
    return py_exe, cli_exe


@pytest.mark.packaging
def test_build_and_isolated_wheel_and_sdist_install(tmp_path: Path) -> None:
    """Wheel and sdist build cleanly, exclude junk, and install into fresh venvs."""
    dist_dir = tmp_path / "dist"
    build_res = subprocess.run(
        [sys.executable, "-m", "build", "--outdir", str(dist_dir)],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
    assert build_res.returncode == 0, build_res.stderr

    wheels = list(dist_dir.glob("*.whl"))
    sdists = list(dist_dir.glob("*.tar.gz"))
    assert len(wheels) == 1
    assert len(sdists) == 1

    wheel_path = wheels[0]
    sdist_path = sdists[0]

    with zipfile.ZipFile(wheel_path) as zf:
        wheel_names = zf.namelist()
    assert "ustaad/__init__.py" in wheel_names
    assert "ustaad/__main__.py" in wheel_names
    assert "ustaad/config/__init__.py" in wheel_names
    assert "ustaad/core/files.py" in wheel_names
    with zipfile.ZipFile(wheel_path) as wheel:
        metadata = wheel.read(
            next(n for n in wheel_names if n.endswith("/METADATA"))
        ).decode()
        assert "Requires-Python: >=3.11" in metadata
        dependency = next(
            line
            for line in metadata.splitlines()
            if line.startswith("Requires-Dist: platformdirs")
        )
        assert ">=4.14.10" in dependency and "<5" in dependency
    assert "ustaad/cli.py" in wheel_names
    assert "ustaad/exit_codes.py" in wheel_names
    assert any(n.endswith("licenses/LICENSE") for n in wheel_names)
    prohibited_parts = {
        ".git",
        ".venv",
        "__pycache__",
        ".pytest_cache",
        ".ruff_cache",
        ".artifacts",
    }
    assert not any(prohibited_parts.intersection(Path(n).parts) for n in wheel_names)

    with tarfile.open(sdist_path, "r:gz") as tf:
        sdist_names = tf.getnames()
    assert any(n.endswith("/pyproject.toml") for n in sdist_names)
    assert all(".artifacts" not in n for n in wheel_names + sdist_names)
    assert not any(n.endswith("/docs/development.md") for n in sdist_names)

    expected_docs = {
        path.relative_to(REPO_ROOT).as_posix()
        for path in (REPO_ROOT / "docs").rglob("*.md")
        if path.relative_to(REPO_ROOT).as_posix() != "docs/development.md"
    }

    assert len(expected_docs) == 27

    sdist_relative_names = {n.partition("/")[2] for n in sdist_names}

    assert expected_docs <= sdist_relative_names
    assert "scripts/check_coverage.py" in sdist_relative_names
    assert any(n.endswith("/LICENSE") for n in sdist_names)
    assert any(n.endswith("/README.md") for n in sdist_names)
    assert not any(
        any(
            bad in Path(n).parts
            for bad in (".venv", ".git", "__pycache__", ".pytest_cache", ".ruff_cache")
        )
        for n in sdist_names
    )

    # Verify isolated wheel installation outside repo
    whl_venv = tmp_path / "venv_whl"
    venv.create(whl_venv, with_pip=True)
    py_whl, cli_whl = _venv_paths(whl_venv)
    offline_args = []
    find_links = os.environ.get("PIP_FIND_LINKS")
    if find_links:
        offline_args = ["--no-index"]
        for location in find_links.split(os.pathsep):
            offline_args.extend(["--find-links", location])
    inst_whl = subprocess.run(
        [str(py_whl), "-m", "pip", "install", *offline_args, str(wheel_path)],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
        timeout=120,
    )
    assert inst_whl.returncode == 0, inst_whl.stderr
    py_whl, cli_whl = _venv_paths(whl_venv)

    loc_whl = subprocess.run(
        [
            str(py_whl),
            "-c",
            "import pathlib, ustaad, platformdirs, ustaad.config, ustaad.core.files; "
            "print(pathlib.Path(ustaad.__file__).resolve())",
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
        timeout=30,
    )
    assert loc_whl.returncode == 0
    assert Path(loc_whl.stdout.strip()).is_relative_to(whl_venv.resolve())

    ver_whl = subprocess.run(
        [str(cli_whl), "--version"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
        timeout=30,
    )
    assert ver_whl.returncode == 0
    assert ver_whl.stdout.strip() == f"ustaad {ustaad.__version__}"

    mod_whl = subprocess.run(
        [str(py_whl), "-m", "ustaad", "--version"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
        timeout=30,
    )
    assert mod_whl.returncode == 0
    assert mod_whl.stdout.strip() == f"ustaad {ustaad.__version__}"

    # Verify isolated sdist installation outside repo
    sdist_venv = tmp_path / "venv_sdist"
    venv.create(sdist_venv, with_pip=True)
    py_sdist, cli_sdist = _venv_paths(sdist_venv)
    inst_sdist = subprocess.run(
        [str(py_sdist), "-m", "pip", "install", *offline_args, str(sdist_path)],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
        timeout=120,
    )
    assert inst_sdist.returncode == 0, inst_sdist.stderr
    py_sdist, cli_sdist = _venv_paths(sdist_venv)

    loc_sdist = subprocess.run(
        [
            str(py_sdist),
            "-c",
            "import pathlib, ustaad, platformdirs, ustaad.config, ustaad.core.files; "
            "print(pathlib.Path(ustaad.__file__).resolve())",
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
        timeout=30,
    )
    assert loc_sdist.returncode == 0
    assert Path(loc_sdist.stdout.strip()).is_relative_to(sdist_venv.resolve())

    ver_sdist = subprocess.run(
        [str(cli_sdist), "--version"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
        timeout=30,
    )
    assert ver_sdist.returncode == 0
    assert ver_sdist.stdout.strip() == f"ustaad {ustaad.__version__}"

    module = subprocess.run(
        [str(py_sdist), "-m", "ustaad", "--version"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert module.returncode == 0, module.stderr
    assert module.stdout == ver_sdist.stdout
    assert module.stderr == ver_sdist.stderr == ""
