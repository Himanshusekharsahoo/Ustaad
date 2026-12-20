"""Batch 06A.6 CLI integration tests for ustaad files validate."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
from pathlib import Path
from typing import Any

from tests._cli_helpers import python_executable
from typer.testing import CliRunner

from ustaad.cli import app, compose
from ustaad.exit_codes import ExitCode


def _run_cli(args: list[str], *, cwd: Path) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["NO_COLOR"] = "1"
    return subprocess.run(
        [python_executable(), "-m", "ustaad", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        timeout=30,
    )


def _snapshot(root: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    for p in sorted(root.rglob("*")):
        rel = p.relative_to(root).as_posix()
        out[rel] = "dir" if p.is_dir() else hashlib.sha256(p.read_bytes()).hexdigest()
    return out


def test_files_validate_cli_profiles_strict_formats_and_safety(tmp_path: Path) -> None:
    """Verify CLI contract, profiles, exit codes, stream routing, and integrity."""
    reg = compose()
    desc = reg.entries["files.validate"]
    assert desc.capabilities.recursive is True

    help_res = _run_cli(["files", "validate", "--help"], cwd=tmp_path)
    assert help_res.returncode == int(ExitCode.SUCCESS)
    assert help_res.stderr == ""
    for opt in (
        "--profile",
        "--recursive",
        "--depth",
        "--strict",
        "--max-name-length",
        "--max-path-length",
        "--limit",
        "--format",
    ):
        assert opt in help_res.stdout

    proj = tmp_path / "val_repo"
    (proj / "sub").mkdir(parents=True)
    (proj / ".git").mkdir()
    (proj / "good.py").write_bytes(b"x = 1\n")
    (proj / ".hidden_very_long_name_for_test.txt").write_bytes(b"hid")
    (proj / "sub" / "nested_very_long_name_for_test.txt").write_bytes(b"nest")
    (proj / "hl_src.txt").write_bytes(b"hl")
    os.link(proj / "hl_src.txt", proj / "hl_dup.txt")
    snap_before = _snapshot(proj)

    # Portable run with no errors -> warnings only from hardlink -> exit 0!
    non_strict = _run_cli(
        ["files", "validate", "--profile", "portable", "--format", "json"], cwd=proj
    )
    assert non_strict.returncode == int(ExitCode.SUCCESS)
    assert non_strict.stderr == ""
    j_ns: dict[str, Any] = json.loads(non_strict.stdout)
    assert j_ns["command_id"] == "files.validate"
    assert j_ns["data"]["profile"] == "portable"
    assert j_ns["data"]["warning_count"] >= 1
    assert j_ns["data"]["error_count"] == 0

    # --strict turns warnings into validation failure (exit 1) routed cleanly in JSON
    strict_res = _run_cli(
        [
            "files",
            "validate",
            str(proj),
            "--profile",
            "portable",
            "--strict",
            "--format",
            "json",
        ],
        cwd=tmp_path,
    )
    assert strict_res.returncode == int(ExitCode.VALIDATION_FAILURE)
    assert json.loads(strict_res.stdout)["exit_code"] == int(
        ExitCode.VALIDATION_FAILURE
    )

    # Recursive --max-name-length 20 triggers FV004 on hidden & nested files -> exit 1
    len_fail = _run_cli(
        [
            "files",
            "validate",
            str(proj),
            "--recursive",
            "--max-name-length",
            "20",
            "--format",
            "plain",
        ],
        cwd=tmp_path,
    )
    assert len_fail.returncode == int(ExitCode.VALIDATION_FAILURE)
    assert len_fail.stderr == ""
    assert "\x1b[" not in len_fail.stdout
    assert "FV004" in len_fail.stdout
    assert "nested_very_long_name_for_test.txt" in len_fail.stdout

    # Non-recursive / --depth 1 omits nested_very_long_name_for_test.txt
    d1_res = _run_cli(
        [
            "files",
            "validate",
            str(proj),
            "--recursive",
            "--depth",
            "1",
            "--max-name-length",
            "20",
            "--format",
            "json",
        ],
        cwd=tmp_path,
    )
    assert d1_res.returncode == int(ExitCode.VALIDATION_FAILURE)
    d1_paths = {f["path"] for f in json.loads(d1_res.stdout)["data"]["findings"]}
    assert ".hidden_very_long_name_for_test.txt" in d1_paths
    assert "sub/nested_very_long_name_for_test.txt" not in d1_paths

    # Invalid arguments exit cleanly with USAGE_ERROR (2) on stderr
    for bad_args in (
        ["files", "validate", str(proj), "--profile", "bogus"],
        ["files", "validate", str(proj), "--recursive", "--depth", "-1"],
        ["files", "validate", str(proj), "--max-name-length", "0"],
        ["files", "validate", str(proj), "--max-path-length", "-1"],
        ["files", "validate", str(proj), "--limit", "-1"],
    ):
        br = _run_cli(bad_args, cwd=tmp_path)
        assert br.returncode == int(ExitCode.USAGE_ERROR)
        assert br.stdout == ""

    # Missing & protected target routing
    assert _run_cli(
        ["files", "validate", str(tmp_path / "missing")], cwd=tmp_path
    ).returncode == int(ExitCode.INPUT_ERROR)
    assert _run_cli(
        ["files", "validate", str(proj / ".git")], cwd=tmp_path
    ).returncode == int(ExitCode.SAFETY_REFUSAL)

    # In-process CliRunner coverage
    runner = CliRunner()
    res_in = runner.invoke(
        app, ["files", "validate", str(proj), "--profile", "linux", "--format", "json"]
    )
    assert res_in.exit_code == 0

    assert _snapshot(proj) == snap_before
