"""Batch 06A.4 CLI and shared-safety integration tests for files inspect and diff."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
from pathlib import Path
from typing import Any

import pytest
from tests._cli_helpers import python_executable

from ustaad.cli import compose
from ustaad.exit_codes import ExitCode


def _run_cli(args: list[str], *, cwd: Path) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["NO_COLOR"] = "1"
    return subprocess.run(
        [python_executable(), "-m", "ustaad", *args],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )


def _snapshot(root: Path) -> dict[str, tuple[str, int]]:
    return {
        p.relative_to(root).as_posix(): (
            hashlib.sha256(p.read_bytes()).hexdigest(),
            p.stat().st_mtime_ns,
        )
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


def test_files_inspect_and_diff_cli_help_formats_and_integrity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Covers R01-R08 + I01/I07/I16/I17/I19 + D01-D24 via CLI & in-process CliRunner."""
    from typer.testing import CliRunner

    from ustaad.cli import app

    reg = compose()
    assert reg.entries["files.inspect"].capabilities.recursive is False
    assert reg.entries["files.diff"].capabilities.recursive is True

    for args in (
        ["files", "inspect", "--help"],
        ["files", "diff", "--help"],
    ):
        hp = _run_cli(args, cwd=tmp_path)
        assert hp.returncode == int(ExitCode.SUCCESS)
        assert hp.stderr == ""

    left = tmp_path / "l"
    right = tmp_path / "r"
    (left / "sub").mkdir(parents=True)
    (right / "sub").mkdir(parents=True)
    sample = left / "pic.png"
    sample.write_bytes(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDRhello")
    (right / "pic.png").write_bytes(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDRhello")
    (left / "sub" / "only_l.txt").write_bytes(b"l")
    (right / "sub" / "added.txt").write_bytes(b"r")

    snap_l = _snapshot(left)
    snap_r = _snapshot(right)

    # CLI inspect plain, human, json + --hex/--bytes validation
    insp_plain = _run_cli(
        ["files", "inspect", str(sample), "--format", "plain"], cwd=tmp_path
    )
    assert insp_plain.returncode == int(ExitCode.SUCCESS)
    assert "\x1b[" not in insp_plain.stdout
    assert "HEX PREVIEW" not in insp_plain.stdout

    insp_json = _run_cli(
        ["files", "inspect", str(sample), "--hex", "--bytes", "8", "--format", "json"],
        cwd=tmp_path,
    )
    assert insp_json.returncode == int(ExitCode.SUCCESS)
    j_insp = json.loads(insp_json.stdout)
    assert j_insp["command_id"] == "files.inspect"
    assert j_insp["data"]["signature"]["id"] == "png"
    assert j_insp["data"]["hex_preview"]["returned_bytes"] == 8

    # --bytes without --hex rejected cleanly on stderr with exit 2
    bad_bytes = _run_cli(
        ["files", "inspect", str(sample), "--bytes", "16"], cwd=tmp_path
    )
    assert bad_bytes.returncode == int(ExitCode.USAGE_ERROR)
    assert bad_bytes.stdout == ""
    assert "--hex" in bad_bytes.stderr

    # Directory inspect works cleanly without recursion
    dir_insp = _run_cli(
        ["files", "inspect", str(left), "--format", "json"], cwd=tmp_path
    )
    assert dir_insp.returncode == int(ExitCode.SUCCESS)
    assert json.loads(dir_insp.stdout)["data"]["type"] == "directory"

    # CLI diff human & JSON across metadata and recursive content modes (exit 0 on diff)
    diff_nr = _run_cli(
        ["files", "diff", str(left), str(right), "--by", "content", "--format", "json"],
        cwd=tmp_path,
    )
    assert diff_nr.returncode == int(ExitCode.SUCCESS)
    d_nr = json.loads(diff_nr.stdout)["data"]
    assert d_nr["recursive"] is False
    assert d_nr["added_count"] == 0  # sub/added.txt not traversed non-recursively

    diff_rec = _run_cli(
        [
            "files",
            "diff",
            str(left),
            str(right),
            "--by",
            "content",
            "--recursive",
            "--include",
            "*.txt",
            "--exclude",
            "none*",
            "--format",
            "json",
        ],
        cwd=tmp_path,
    )
    assert diff_rec.returncode == int(ExitCode.SUCCESS)
    d_rec = json.loads(diff_rec.stdout)["data"]
    assert d_rec["added_count"] == 1 and d_rec["removed_count"] == 1

    # Missing, protected, symlink, and type-mismatch exit codes cleanly routed to stderr
    assert _run_cli(
        ["files", "inspect", str(tmp_path / "missing")], cwd=tmp_path
    ).returncode == int(ExitCode.INPUT_ERROR)
    prot_git = tmp_path / ".git"
    prot_git.mkdir()
    assert _run_cli(
        ["files", "inspect", str(prot_git)], cwd=tmp_path
    ).returncode == int(ExitCode.SAFETY_REFUSAL)
    assert _run_cli(
        ["files", "diff", str(sample), str(right)], cwd=tmp_path
    ).returncode == int(ExitCode.USAGE_ERROR)

    # Hard-linked entry makes dir diff incomplete with indeterminate entry & warning
    hl_dir = tmp_path / "hl_r"
    hl_dir.mkdir()
    hl_target = tmp_path / "hl_src.txt"
    hl_target.write_bytes(b"hl")
    os.link(hl_target, hl_dir / "hl_link.txt")
    hl_cli = _run_cli(
        ["files", "diff", str(left), str(hl_dir), "--format", "json"], cwd=tmp_path
    )
    assert hl_cli.returncode == int(ExitCode.SUCCESS)
    j_hl = json.loads(hl_cli.stdout)
    assert j_hl["data"]["complete"] is False
    assert j_hl["data"]["indeterminate_count"] >= 1
    assert any("hard-linked" in w for w in j_hl["warnings"])
    hl_target.unlink()

    # Exit code 6 via CLI when unreadable directory causes incomplete scan
    real_scandir: Any = os.scandir

    def _deny_sub(p: Any) -> Any:
        if Path(p) == left / "sub":
            raise PermissionError("denied")
        return real_scandir(p)

    with monkeypatch.context() as m:
        m.setattr(os, "scandir", _deny_sub)
        p_res = CliRunner().invoke(
            app,
            ["files", "diff", str(left), str(right), "--recursive", "--format", "json"],
        )
    assert p_res.exit_code == int(ExitCode.PARTIAL_FAILURE)
    assert json.loads(p_res.stdout)["exit_code"] == int(ExitCode.PARTIAL_FAILURE)

    # --format plain produces plain human output without ANSI escapes; invalid opts fail
    plain_insp = _run_cli(
        ["files", "inspect", str(sample), "--format", "plain"], cwd=tmp_path
    )
    assert plain_insp.returncode == int(ExitCode.SUCCESS)
    assert "\x1b[" not in plain_insp.stdout
    assert "png image" in plain_insp.stdout.lower()

    for bad_args in (
        ["files", "diff", str(left), str(right), "--by", "bogus"],
        ["files", "diff", str(left), str(right), "--limit", "-1"],
        ["files", "diff", str(left), str(right), "--recursive", "--depth", "-1"],
    ):
        bad_res = _run_cli(bad_args, cwd=tmp_path)
        assert bad_res.returncode == int(ExitCode.USAGE_ERROR)
        assert bad_res.stdout == ""

    # In-process CliRunner coverage for inspect and diff Typer handlers
    runner = CliRunner()
    assert runner.invoke(app, ["files", "inspect", str(sample), "--hex"]).exit_code == 0
    assert (
        runner.invoke(
            app,
            [
                "files",
                "diff",
                str(left),
                str(right),
                "--recursive",
                "--depth",
                "2",
                "--limit",
                "5",
            ],
        ).exit_code
        == 0
    )

    # Batch 06B CLI: inspect --checksum & diff --by checksum
    insp_cs = _run_cli(
        [
            "files",
            "inspect",
            str(sample),
            "--checksum",
            "--algorithm",
            "sha256",
            "--format",
            "json",
        ],
        cwd=tmp_path,
    )
    assert insp_cs.returncode == int(ExitCode.SUCCESS)
    assert json.loads(insp_cs.stdout)["data"]["checksum"]["algorithm"] == "sha256"

    diff_cs = _run_cli(
        [
            "files",
            "diff",
            str(left),
            str(right),
            "--by",
            "checksum",
            "--algorithm",
            "sha512",
            "--recursive",
            "--format",
            "json",
        ],
        cwd=tmp_path,
    )
    assert diff_cs.returncode == int(ExitCode.SUCCESS)
    assert json.loads(diff_cs.stdout)["data"]["algorithm"] == "sha512"

    # --algorithm rejected when --by metadata or --checksum omitted
    assert _run_cli(
        ["files", "inspect", str(sample), "--algorithm", "sha256"], cwd=tmp_path
    ).returncode == int(ExitCode.USAGE_ERROR)
    assert _run_cli(
        ["files", "diff", str(left), str(right), "--algorithm", "sha256"],
        cwd=tmp_path,
    ).returncode == int(ExitCode.USAGE_ERROR)

    assert _snapshot(left) == snap_l
    assert _snapshot(right) == snap_r
