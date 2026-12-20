"""Batch 06A.5 CLI integration tests for ustaad files report and export."""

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
from ustaad.core import Effect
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


def test_files_report_cli_options_export_and_safety(tmp_path: Path) -> None:
    """Verify files.report descriptor, CLI flags, formats, export, and errors."""
    reg = compose()
    desc = reg.entries["files.report"]
    assert Effect.READ in desc.capabilities.effects
    assert Effect.CREATE in desc.capabilities.effects
    assert desc.capabilities.recursive is True

    help_res = _run_cli(["files", "report", "--help"], cwd=tmp_path)
    assert help_res.returncode == int(ExitCode.SUCCESS)
    assert help_res.stderr == ""
    for opt in (
        "--recursive",
        "--depth",
        "--top",
        "--include",
        "--exclude",
        "--include-hidden",
        "--no-gitignore",
        "--no-default-excludes",
        "--format",
        "--output",
    ):
        assert opt in help_res.stdout

    proj = tmp_path / "repo"
    (proj / "sub").mkdir(parents=True)
    (proj / "empty_dir").mkdir()
    (proj / ".git").mkdir()
    (proj / ".gitignore").write_text("*.tmp\n", encoding="utf-8")
    (proj / "main.py").write_bytes(b"print('hello')\n")
    (proj / "skip.tmp").write_bytes(b"ignored")
    (proj / ".hidden.txt").write_bytes(b"hid")
    (proj / "sub" / "notes.md").write_bytes(b"# Hi\n")

    snap_proj = _snapshot(proj)

    # Default current directory target + plain format
    plain = _run_cli(["files", "report", "--format", "plain"], cwd=proj)
    assert plain.returncode == int(ExitCode.SUCCESS)
    assert "\x1b[" not in plain.stdout
    assert "EXTENSIONS" in plain.stdout and "MODIFIED DISTRIBUTION" in plain.stdout

    # Filters + JSON output to stdout with clean stderr
    j_res = _run_cli(
        [
            "files",
            "report",
            str(proj),
            "--recursive",
            "--include-hidden",
            "--no-gitignore",
            "--top",
            "5",
            "--include",
            "*.py",
            "--include",
            "*.tmp",
            "--exclude",
            "none*",
            "--format",
            "json",
        ],
        cwd=tmp_path,
    )
    assert j_res.returncode == int(ExitCode.SUCCESS)
    assert j_res.stderr == ""
    payload = json.loads(j_res.stdout)
    assert payload["command_id"] == "files.report"
    assert payload["data"]["files"] == 2  # main.py + skip.tmp (--no-gitignore)

    # Safe JSON export via CLI
    out_file = tmp_path / "exported.json"
    exp_res = _run_cli(
        [
            "files",
            "report",
            str(proj),
            "--recursive",
            "--depth",
            "2",
            "--format",
            "json",
            "--output",
            str(out_file),
        ],
        cwd=tmp_path,
    )
    assert exp_res.returncode == int(ExitCode.SUCCESS)
    assert exp_res.stderr == ""
    assert out_file.is_file()
    stdout_env = json.loads(exp_res.stdout)
    assert stdout_env["data"]["exported"] is True
    file_doc: dict[str, Any] = json.loads(out_file.read_text(encoding="utf-8"))
    assert file_doc["schema_version"] == "1.0"
    assert file_doc["report"]["files"] == 2  # main.py + sub/notes.md
    assert file_doc["report"]["empty_directories"]["confirmed_total"] == 1

    # Collision on existing exported.json -> exit 4 on stderr, stdout empty, preserved
    raw_before = out_file.read_bytes()
    col_res = _run_cli(
        ["files", "report", str(proj), "--output", str(out_file)], cwd=tmp_path
    )
    assert col_res.returncode == int(ExitCode.SAFETY_REFUSAL)
    assert col_res.stdout == ""
    assert "already exists" in col_res.stderr.lower()
    assert out_file.read_bytes() == raw_before

    # Missing parent directory -> exit 3 on stderr, parent not created
    missing_parent = tmp_path / "missing_dir" / "rep.json"
    mp_res = _run_cli(
        ["files", "report", str(proj), "--output", str(missing_parent)], cwd=tmp_path
    )
    assert mp_res.returncode == int(ExitCode.INPUT_ERROR)
    assert mp_res.stdout == ""
    assert not (tmp_path / "missing_dir").exists()

    # Protected destination (.git) -> exit 4 on stderr
    git_dest = proj / ".git" / "rep.json"
    gd_res = _run_cli(
        ["files", "report", str(proj), "--output", str(git_dest)], cwd=tmp_path
    )
    assert gd_res.returncode == int(ExitCode.SAFETY_REFUSAL)
    assert gd_res.stdout == ""
    assert not git_dest.exists()

    # Invalid options (--top -1, --depth -1) -> exit 2 on stderr, empty stdout
    for bad in (
        ["files", "report", str(proj), "--top", "-1"],
        ["files", "report", str(proj), "--recursive", "--depth", "-1"],
    ):
        br = _run_cli(bad, cwd=tmp_path)
        assert br.returncode == int(ExitCode.USAGE_ERROR)
        assert br.stdout == ""

    # In-process CliRunner coverage
    runner = CliRunner()
    assert runner.invoke(app, ["files", "report", str(proj)]).exit_code == 0

    assert _snapshot(proj) == snap_proj
