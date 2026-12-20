"""CLI integration, subprocess stream, and JSON envelope tests for JSON Toolkit."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
from decimal import Decimal
from pathlib import Path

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


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_json_command_discovery_and_help(tmp_path: Path) -> None:
    entries = set(compose().entries)
    expected = {
        "json.format",
        "json.validate",
        "json.minify",
        "json.diff",
        "json.query",
        "json.stats",
    }
    assert expected <= entries
    assert len(entries) == 115

    root_help = _run_cli(["--help"], cwd=tmp_path)
    assert root_help.returncode == int(ExitCode.SUCCESS)
    assert "json" in root_help.stdout
    assert "JSON utilities" in root_help.stdout

    json_help = _run_cli(["json", "--help"], cwd=tmp_path)
    assert json_help.returncode == int(ExitCode.SUCCESS)
    for sub in ("format", "validate", "minify", "diff", "query", "stats"):
        assert sub in json_help.stdout
        sub_exe = _run_cli(["json", sub, "--help"], cwd=tmp_path)
        sub_mod = _run_module(["json", sub, "--help"], cwd=tmp_path)
        assert sub_exe.returncode == int(ExitCode.SUCCESS)
        assert sub_mod.returncode == int(ExitCode.SUCCESS)


def test_json_format_minify_validate_subprocess_contracts(tmp_path: Path) -> None:
    src = tmp_path / "data ✨.json"
    raw = (
        b"\xef\xbb\xbf"
        b'{"z": 1, "a": {"price": 12345678901234567890.001234567890123456789, '
        b'"tag": "h\xc3\xa9llo"}}'
    )
    src.write_bytes(raw)
    src_sha = _sha256(src)

    # 1. Dry-run format
    dry_out = tmp_path / "dry formatted.json"
    dry_res = _run_cli(
        [
            "json",
            "format",
            src.name,
            "--indent",
            "4",
            "--sort-keys",
            "-o",
            dry_out.name,
            "--dry-run",
        ],
        cwd=tmp_path,
    )
    assert dry_res.returncode == int(ExitCode.SUCCESS)
    assert dry_res.stderr == ""
    assert not dry_out.exists()
    assert _sha256(src) == src_sha

    # 2. Real format + overwrite refusal stream separation
    fmt_out = tmp_path / "formatted ✨.json"
    fmt_res = _run_cli(
        [
            "json",
            "format",
            src.name,
            "--indent",
            "4",
            "--sort-keys",
            "-o",
            fmt_out.name,
        ],
        cwd=tmp_path,
    )
    assert fmt_res.returncode == int(ExitCode.SUCCESS)
    assert fmt_res.stderr == ""
    assert "USTAAD / JSON FORMAT" in fmt_res.stdout
    assert "12345678901234567890.001234567890123456789" in fmt_out.read_text("utf-8")
    assert _sha256(src) == src_sha

    overwrite_res = _run_cli(
        ["json", "format", src.name, "-o", fmt_out.name], cwd=tmp_path
    )
    assert overwrite_res.returncode == int(ExitCode.SAFETY_REFUSAL)
    assert overwrite_res.stdout == ""
    assert "[ERROR]" in overwrite_res.stderr
    assert "execution failed" not in overwrite_res.stderr

    bad_indent = _run_cli(
        ["json", "format", src.name, "--indent", "9", "-o", "nope.json"],
        cwd=tmp_path,
    )
    assert bad_indent.returncode == int(ExitCode.USAGE_ERROR)
    assert bad_indent.stdout == ""
    assert bad_indent.stderr != ""

    # 3. Minify (plain and JSON envelope)
    min_out = tmp_path / "min.json"
    min_res = _run_cli(
        ["json", "minify", fmt_out.name, "-o", min_out.name, "--format", "json"],
        cwd=tmp_path,
    )
    assert min_res.returncode == int(ExitCode.SUCCESS)
    assert min_res.stderr == ""
    min_env = json.loads(min_res.stdout)
    assert min_env["command_id"] == "json.minify"
    assert min_env["status"] == "success"
    assert min_out.read_bytes().endswith(b"}")

    # 4. Validate valid, duplicate-key invalid, and missing input
    val_ok = _run_cli(["json", "validate", src.name, "--format", "json"], cwd=tmp_path)
    assert val_ok.returncode == int(ExitCode.SUCCESS)
    assert json.loads(val_ok.stdout)["data"]["valid"] is True

    dup_file = tmp_path / "dup.json"
    dup_file.write_text('{"a": 1, "\\u0061": 2}', encoding="utf-8")
    val_dup = _run_cli(
        ["json", "validate", dup_file.name, "--format", "json"], cwd=tmp_path
    )
    assert val_dup.returncode == int(ExitCode.VALIDATION_FAILURE)
    assert val_dup.stderr.strip() == "ustaad: execution failed"
    dup_env = json.loads(val_dup.stdout)
    assert dup_env["status"] == "validation_failed"
    assert dup_env["exit_code"] == 1
    assert dup_env["data"]["duplicate_key"] is True

    val_dup_human = _run_cli(["json", "validate", dup_file.name], cwd=tmp_path)
    assert val_dup_human.returncode == int(ExitCode.VALIDATION_FAILURE)
    assert val_dup_human.stderr == ""
    assert "Duplicate object key" in val_dup_human.stdout

    miss_res = _run_cli(["json", "validate", "absent.json"], cwd=tmp_path)
    assert miss_res.returncode == int(ExitCode.INPUT_ERROR)
    assert miss_res.stdout == ""
    assert miss_res.stderr != ""


def test_json_diff_query_stats_cli_and_control_sanitization(tmp_path: Path) -> None:
    left = tmp_path / "left.json"
    right = tmp_path / "right.json"
    left.write_text(
        '{"items": [1, 2], "app.version": "1.0", '
        '"hp": 0.12345678901234567890123456789, "nullval": null, '
        '"ansi\\u001b]8;;https://evil.test\\u0007key": "ok"}',
        encoding="utf-8",
    )
    right.write_text(
        '{"hp": 0.12345678901234567890123456789, "items": [2, 1], '
        '"app.version": "1.0", "nullval": null, '
        '"ansi\\u001b]8;;https://evil.test\\u0007key": "ok"}',
        encoding="utf-8",
    )
    l_sha = _sha256(left)
    r_sha = _sha256(right)

    # Ordered diff detects mismatch (equal=False); unordered reports equal=True
    diff_ord = _run_cli(
        ["json", "diff", left.name, right.name, "--format", "json"],
        cwd=tmp_path,
    )
    assert diff_ord.returncode == int(ExitCode.SUCCESS)
    assert diff_ord.stderr == ""
    diff_env = json.loads(diff_ord.stdout)
    assert diff_env["data"]["equal"] is False

    diff_unord = _run_cli(
        ["json", "diff", left.name, right.name, "--unordered-arrays"],
        cwd=tmp_path,
    )
    assert diff_unord.returncode == int(ExitCode.SUCCESS)
    assert diff_unord.stderr == ""
    assert _sha256(left) == l_sha and _sha256(right) == r_sha

    # Query preserves exact Decimal in JSON envelope, resolves bracket keys & null
    q_hp = _run_cli(
        ["json", "query", left.name, "hp", "--format", "json"],
        cwd=tmp_path,
    )
    assert q_hp.returncode == int(ExitCode.SUCCESS)
    q_env = json.loads(q_hp.stdout, parse_float=Decimal)
    assert q_env["data"]["value"] == Decimal("0.12345678901234567890123456789")

    q_bracket = _run_cli(
        ["json", "query", left.name, '["app.version"]'],
        cwd=tmp_path,
    )
    assert q_bracket.returncode == int(ExitCode.SUCCESS)
    assert "1.0" in q_bracket.stdout

    q_null = _run_cli(
        ["json", "query", left.name, "nullval", "--format", "json"],
        cwd=tmp_path,
    )
    assert q_null.returncode == int(ExitCode.SUCCESS)
    assert json.loads(q_null.stdout)["data"]["value"] is None

    q_miss = _run_cli(
        ["json", "query", left.name, "missing.key"],
        cwd=tmp_path,
    )
    assert q_miss.returncode == int(ExitCode.VALIDATION_FAILURE)
    assert q_miss.stderr == ""
    assert "not found" in q_miss.stdout

    q_bad = _run_cli(
        ["json", "query", left.name, "items[-1]"],
        cwd=tmp_path,
    )
    assert q_bad.returncode == int(ExitCode.USAGE_ERROR)
    assert q_bad.stdout == ""
    assert q_bad.stderr != ""

    # Stats + all commands via in-process Typer invocation (--format plain)
    runner = CliRunner()
    cwd_before = os.getcwd()
    try:
        os.chdir(tmp_path)
        res_plain = runner.invoke(
            app, ["json", "stats", left.name, "--format", "plain"]
        )
        assert res_plain.exit_code == int(ExitCode.SUCCESS)
        assert "\x1b" not in res_plain.stdout

        assert runner.invoke(
            app,
            ["json", "format", left.name, "-o", "cli_fmt.json", "--format", "plain"],
        ).exit_code == int(ExitCode.SUCCESS)
        assert runner.invoke(
            app, ["json", "validate", left.name, "--format", "plain"]
        ).exit_code == int(ExitCode.SUCCESS)
        assert runner.invoke(
            app,
            ["json", "minify", left.name, "-o", "cli_min.json", "--dry-run"],
        ).exit_code == int(ExitCode.SUCCESS)
        assert runner.invoke(
            app,
            ["json", "diff", left.name, right.name, "--unordered-arrays"],
        ).exit_code == int(ExitCode.SUCCESS)
        assert runner.invoke(
            app, ["json", "query", left.name, "nullval"]
        ).exit_code == int(ExitCode.SUCCESS)

        res_json = _run_cli(
            ["json", "stats", left.name, "--format", "json"], cwd=tmp_path
        )
        assert res_json.returncode == int(ExitCode.SUCCESS)
        st_env = json.loads(res_json.stdout)
        assert st_env["data"]["total_nodes"] == 8
    finally:
        os.chdir(cwd_before)


def test_b03_ui_001_literal_brackets_and_security_preservation(tmp_path: Path) -> None:
    """Verify literal square brackets in paths/output while preserving escaping."""
    doc = tmp_path / "report [2026].json"
    doc.write_text(
        '{"a": [10, 20], "app.v": "1.0", '
        '"markup": "[red]evil[/red]", '
        '"literal_esc": "\\\\u005bkeep\\\\u005d", '
        '"ctrl": "x\\u001b]8;;https://evil.test\\u0007y\\u202ez"}',
        encoding="utf-8",
    )
    other = tmp_path / "other [2026].json"
    other.write_text(
        '{"a": [10, 99], "app.v": "1.0", '
        '"markup": "[red]evil[/red]", '
        '"literal_esc": "\\\\u005bkeep\\\\u005d", '
        '"ctrl": "x\\u001b]8;;https://evil.test\\u0007y\\u202ez"}',
        encoding="utf-8",
    )

    # 1. JSON Query success path renders $["app.v"] literally (never \u005b)
    q_ok = _run_cli(["json", "query", doc.name, '["app.v"]'], cwd=tmp_path)
    assert q_ok.returncode == int(ExitCode.SUCCESS)
    assert '$["app.v"]' in q_ok.stdout
    assert "\\u005b" not in q_ok.stdout
    assert "\\u005d" not in q_ok.stdout

    # 2. JSON Query unresolved array index path renders a[99] literally
    q_miss = _run_cli(["json", "query", doc.name, "$.a[99]"], cwd=tmp_path)
    assert q_miss.returncode == int(ExitCode.VALIDATION_FAILURE)
    assert "$.a[99]" in q_miss.stdout
    assert "\\u005b" not in q_miss.stdout
    assert "\\u005d" not in q_miss.stdout

    # 3. JSON Diff indexed paths render $.a[1] cleanly without unicode bracket escapes
    diff_res = _run_cli(["json", "diff", doc.name, other.name], cwd=tmp_path)
    assert diff_res.returncode == int(ExitCode.SUCCESS)
    assert "$.a[1]" in diff_res.stdout
    assert "\\u005b" not in diff_res.stdout
    assert "\\u005d" not in diff_res.stdout

    diff_json = _run_cli(
        ["json", "diff", doc.name, other.name, "--format", "json"], cwd=tmp_path
    )
    assert diff_json.returncode == int(ExitCode.SUCCESS)
    diff_env = json.loads(diff_json.stdout)
    assert diff_env["data"]["differences"][0]["path"] == "$.a[1]"

    # 4. Literal \u005b remains literal, markup is literal, controls remain escaped
    q_lit = _run_cli(["json", "query", doc.name, "literal_esc"], cwd=tmp_path)
    assert q_lit.returncode == int(ExitCode.SUCCESS)
    assert '"\\\\u005bkeep\\\\u005d"' in q_lit.stdout

    q_markup = _run_cli(["json", "query", doc.name, "markup"], cwd=tmp_path)
    assert q_markup.returncode == int(ExitCode.SUCCESS)
    assert "[red]evil[/red]" in q_markup.stdout
    assert "\x1b[" not in q_markup.stdout

    q_ctrl = _run_cli(["json", "query", doc.name, "ctrl"], cwd=tmp_path)
    assert q_ctrl.returncode == int(ExitCode.SUCCESS)
    assert "\\u001b" in q_ctrl.stdout
    assert "\\u0007" in q_ctrl.stdout
    assert "\\u202e" in q_ctrl.stdout
    assert "\x1b" not in q_ctrl.stdout
    assert "\u202e" not in q_ctrl.stdout

    # 5. Bracket filenames & raw intentional formatted output preserved
    fmt_out = tmp_path / "formatted [2026].json"
    fmt_res = _run_cli(["json", "format", doc.name, "-o", fmt_out.name], cwd=tmp_path)
    assert fmt_res.returncode == int(ExitCode.SUCCESS)
    assert "formatted [2026].json" in fmt_res.stdout
    assert "\\u005b" not in fmt_res.stdout
    parsed_fmt = json.loads(fmt_out.read_text(encoding="utf-8"))
    assert parsed_fmt["literal_esc"] == "\\u005bkeep\\u005d"
    assert parsed_fmt["markup"] == "[red]evil[/red]"
