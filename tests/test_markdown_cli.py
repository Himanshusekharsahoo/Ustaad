"""CLI integration, JSON envelope, and stream tests for Markdown Toolkit."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest
from tests._cli_helpers import python_executable, ustaad_executable
from typer.testing import CliRunner

from ustaad.cli import app, compose
from ustaad.exit_codes import ExitCode


def _run_cli(
    args: list[str], *, cwd: Path, no_color: bool = True
) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    if no_color:
        env["NO_COLOR"] = "1"
    cmd = [str(ustaad_executable()), *args]
    return subprocess.run(
        cmd,
        cwd=cwd,
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
        timeout=30,
    )


def _run_module(args: list[str], *, cwd: Path) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    env["NO_COLOR"] = "1"
    return subprocess.run(
        [python_executable(), "-m", "ustaad", *args],
        cwd=cwd,
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
        timeout=30,
    )


def test_markdown_command_discovery_and_help(tmp_path: Path) -> None:
    entries = set(compose().entries)
    assert {"md.clean", "md.check", "md.toc", "md.links", "md.stats"} <= entries

    root_help = _run_cli(["--help"], cwd=tmp_path)
    assert root_help.returncode == int(ExitCode.SUCCESS)
    assert "md" in root_help.stdout
    assert "Markdown utilities" in root_help.stdout

    md_help = _run_cli(["md", "--help"], cwd=tmp_path)
    assert md_help.returncode == int(ExitCode.SUCCESS)
    for sub in ("clean", "check", "toc", "links", "stats"):
        assert sub in md_help.stdout
        sub_exe = _run_cli(["md", sub, "--help"], cwd=tmp_path)
        sub_mod = _run_module(["md", sub, "--help"], cwd=tmp_path)
        assert sub_exe.returncode == int(ExitCode.SUCCESS)
        assert sub_mod.returncode == int(ExitCode.SUCCESS)


def test_md_clean_check_toc_links_stats_subprocess(tmp_path: Path) -> None:
    doc = tmp_path / "sample ✨.md"
    raw = (
        b"---\n"
        b"title: Sample\n"
        b"---\n"
        b"# Title  \n"
        b"\n\n\n"
        b"### Skipped Level\n"
        b"Line with \x1b]8;;https://evil.test\x07esc  \n"
        b"Next line   \n"
        b"[ok \x1btest](https://example.org)\n"
        b"[local](missing.md)\n"
        b"```py\n"
        b"code = 1   \n"
        b"```\n"
    )
    doc.write_bytes(raw)

    # 1. md stats JSON + plain
    stats_json = _run_cli(["md", "stats", doc.name, "--format", "json"], cwd=tmp_path)
    assert stats_json.returncode == int(ExitCode.SUCCESS)
    assert stats_json.stderr == ""
    stats_env = json.loads(stats_json.stdout)
    assert stats_env["command_id"] == "md.stats"
    assert stats_env["data"]["total_headings"] == 2
    assert stats_env["data"]["front_matter_present"] is True

    stats_plain = _run_cli(["md", "stats", doc.name, "--format", "plain"], cwd=tmp_path)
    assert stats_plain.returncode == int(ExitCode.SUCCESS)
    assert "USTAAD / MD STATS" in stats_plain.stdout

    # 2. md check: default passes (only warnings), --strict fails with exit 1 ON STDOUT
    chk_def = _run_cli(["md", "check", doc.name], cwd=tmp_path)
    assert chk_def.returncode == int(ExitCode.SUCCESS)
    assert "FINDINGS" in chk_def.stdout

    chk_strict = _run_cli(["md", "check", doc.name, "--strict"], cwd=tmp_path)
    assert chk_strict.returncode == int(ExitCode.VALIDATION_FAILURE)
    assert chk_strict.stderr == ""
    assert "VALIDATION_FAILED" in chk_strict.stdout
    assert "MD004" in chk_strict.stdout
    assert "MD006" in chk_strict.stdout

    # Validation failure JSON envelope preserved on stdout when exit_code == 1
    chk_json = _run_cli(
        ["md", "check", doc.name, "--strict", "--format", "json"], cwd=tmp_path
    )
    assert chk_json.returncode == int(ExitCode.VALIDATION_FAILURE)
    chk_env = json.loads(chk_json.stdout)
    assert chk_env["exit_code"] == 1
    assert chk_env["status"] == "validation_failed"
    assert len(chk_env["findings"]) >= 3
    assert "findings_detail" in chk_env["data"]
    assert chk_json.stderr.strip() == "ustaad: execution failed"

    # Missing input routes error to stderr with empty stdout
    chk_miss = _run_cli(["md", "check", "missing.md"], cwd=tmp_path)
    assert chk_miss.returncode == int(ExitCode.INPUT_ERROR)
    assert chk_miss.stdout == ""
    assert "Input file does not exist." in chk_miss.stderr

    # 3. md toc: JSON + dry-run + export + existing refusal
    toc_json = _run_cli(
        [
            "md",
            "toc",
            doc.name,
            "--min-level",
            "1",
            "--max-level",
            "3",
            "--format",
            "json",
        ],
        cwd=tmp_path,
    )
    assert toc_json.returncode == int(ExitCode.SUCCESS)
    toc_env = json.loads(toc_json.stdout)
    assert len(toc_env["data"]["headings"]) == 2

    toc_out = tmp_path / "toc.md"
    toc_dry = _run_cli(
        ["md", "toc", doc.name, "-o", toc_out.name, "--dry-run"], cwd=tmp_path
    )
    assert toc_dry.returncode == int(ExitCode.SUCCESS)
    assert not toc_out.exists()

    toc_exp = _run_cli(["md", "toc", doc.name, "-o", toc_out.name], cwd=tmp_path)
    assert toc_exp.returncode == int(ExitCode.SUCCESS)
    assert "- [Title](#title)" in toc_out.read_text(encoding="utf-8")

    # 4. md links: control characters escaped, JSON counts, --check-local
    links_plain = _run_cli(["md", "links", doc.name, "--check-local"], cwd=tmp_path)
    assert links_plain.returncode == int(ExitCode.SUCCESS)
    assert "\x1b" not in links_plain.stdout
    assert "\\u001b" in links_plain.stdout
    assert "[missing]" in links_plain.stdout

    links_json = _run_cli(
        ["md", "links", doc.name, "--type", "external", "--format", "json"],
        cwd=tmp_path,
    )
    assert links_json.returncode == int(ExitCode.SUCCESS)
    links_env = json.loads(links_json.stdout)
    assert links_env["data"]["matching_count"] == 1

    # 5. md clean: dry-run, real execution, existing refusal (4 on stderr), no-op (2)
    cleaned = tmp_path / "cleaned ✨.md"
    cln_dry = _run_cli(
        [
            "md",
            "clean",
            doc.name,
            "--trim-trailing-whitespace",
            "--collapse-blank-lines",
            "-o",
            cleaned.name,
            "--dry-run",
        ],
        cwd=tmp_path,
    )
    assert cln_dry.returncode == int(ExitCode.SUCCESS)
    assert not cleaned.exists()

    cln_ok = _run_cli(
        [
            "md",
            "clean",
            doc.name,
            "--trim-trailing-whitespace",
            "--collapse-blank-lines",
            "--line-ending",
            "lf",
            "-o",
            cleaned.name,
        ],
        cwd=tmp_path,
    )
    assert cln_ok.returncode == int(ExitCode.SUCCESS)
    assert cleaned.is_file()
    assert doc.read_bytes() == raw

    cln_over = _run_cli(
        ["md", "clean", doc.name, "--collapse-blank-lines", "-o", cleaned.name],
        cwd=tmp_path,
    )
    assert cln_over.returncode == int(ExitCode.SAFETY_REFUSAL)
    assert cln_over.stdout == ""
    assert "Output file already exists." in cln_over.stderr

    cln_noop = _run_cli(["md", "clean", doc.name, "-o", "another.md"], cwd=tmp_path)
    assert cln_noop.returncode == int(ExitCode.USAGE_ERROR)
    assert cln_noop.stdout == ""
    assert "No Markdown cleanup operation selected." in cln_noop.stderr


def test_inprocess_cli_all_five_markdown_commands(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    src = tmp_path / "note.md"
    src.write_bytes(b"# Hello\n\n\nBody   \n[link](https://example.com)\n")
    dst = tmp_path / "note_clean.md"
    toc_dst = tmp_path / "note_toc.md"

    runner = CliRunner()
    assert (
        runner.invoke(
            app,
            [
                "md",
                "clean",
                str(src),
                "--trim-trailing-whitespace",
                "-o",
                str(dst),
            ],
        ).exit_code
        == 0
    )
    assert runner.invoke(app, ["md", "check", str(src), "--strict"]).exit_code == 1
    assert (
        runner.invoke(app, ["md", "toc", str(src), "-o", str(toc_dst)]).exit_code == 0
    )
    assert (
        runner.invoke(
            app, ["md", "links", str(src), "--check-local", "--format", "json"]
        ).exit_code
        == 0
    )
    assert (
        runner.invoke(app, ["md", "stats", str(src), "--format", "json"]).exit_code == 0
    )
    assert (
        runner.invoke(app, ["md", "stats", str(src), "--format", "bogus"]).exit_code
        == 2
    )
