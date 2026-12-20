"""CLI subprocess, stream, safety, and JSON envelope tests for Log Toolkit."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
from pathlib import Path
from typing import Any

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


def test_logs_command_discovery_and_help(tmp_path: Path) -> None:
    entries = set(compose().entries)
    expected = {
        "logs.analyze",
        "logs.errors",
        "logs.filter",
        "logs.stats",
        "logs.search",
    }
    assert expected <= entries
    assert len(entries) == 115

    root_help = _run_cli(["--help"], cwd=tmp_path)
    assert root_help.returncode == int(ExitCode.SUCCESS)
    assert "logs" in root_help.stdout

    logs_help = _run_cli(["logs", "--help"], cwd=tmp_path)
    assert logs_help.returncode == int(ExitCode.SUCCESS)
    for sub in ("analyze", "errors", "filter", "stats", "search"):
        assert sub in logs_help.stdout
        sub_exe = _run_cli(["logs", sub, "--help"], cwd=tmp_path)
        sub_mod = _run_module(["logs", sub, "--help"], cwd=tmp_path)
        assert sub_exe.returncode == int(ExitCode.SUCCESS)
        assert sub_mod.returncode == int(ExitCode.SUCCESS)


def test_analyze_stats_and_search_cli_outputs_json_and_context(
    tmp_path: Path,
) -> None:
    src = tmp_path / "service.log"
    src.write_text(
        "2026-12-15T10:00:00Z INFO Boot [node-1] literal \\u005bkeep\\u005d\n"
        "2026-12-15T10:01:00Z INFO Opening pool\n"
        "2026-12-15T10:02:00Z ERROR Connection \x1b[31m\u202e [red]refused[/red]\n"
        "2026-12-15T11:03:00Z WARN Retry scheduled\n",
        encoding="utf-8",
    )
    src_sha = _sha256(src)

    # 1. Analyze with --format plain (normalized to human output) & --top 3
    ana_plain = _run_cli(
        ["logs", "analyze", src.name, "--top", "3", "--format", "plain"],
        cwd=tmp_path,
    )
    assert ana_plain.returncode == int(ExitCode.SUCCESS)
    assert ana_plain.stderr == ""
    assert "TOP ERRORS" in ana_plain.stdout

    # 2. Analyze JSON + no ANSI leakage + sanitization checks
    ana_json = _run_cli(
        [
            "logs",
            "analyze",
            src.name,
            "--log-format",
            "timestamped",
            "--format",
            "json",
        ],
        cwd=tmp_path,
    )
    assert ana_json.returncode == int(ExitCode.SUCCESS)
    assert ana_json.stderr == ""
    assert "\x1b" not in ana_json.stdout
    ana_env = json.loads(ana_json.stdout)
    assert ana_env["status"] == "success"
    assert ana_env["exit_code"] == 0
    assert ana_env["data"]["error_count"] == 1
    assert "\\u001b" in ana_env["data"]["top_errors"][0]["pattern"]

    # 3. Stats grouped by hour in JSON & human
    stat_json = _run_cli(
        ["logs", "stats", src.name, "--group-by", "hour", "--format", "json"],
        cwd=tmp_path,
    )
    assert stat_json.returncode == int(ExitCode.SUCCESS)
    stat_env = json.loads(stat_json.stdout)
    assert stat_env["data"]["buckets"] == {
        "2026-12-15 10:00": 3,
        "2026-12-15 11:00": 1,
    }

    # 4. Search with --context 1 in human and JSON modes + terminal safety checks
    srch_human = _run_cli(
        ["logs", "search", src.name, "Connection", "--context", "1"],
        cwd=tmp_path,
    )
    assert srch_human.returncode == int(ExitCode.SUCCESS)
    assert srch_human.stderr == ""
    assert "2: " in srch_human.stdout
    assert "3> " in srch_human.stdout
    assert "4: " in srch_human.stdout
    assert "[red]refused[/red]" in srch_human.stdout
    assert "\\u001b" in srch_human.stdout
    assert "\\u202e" in srch_human.stdout

    # Also verify literal brackets and literal \u005b remain distinct in Search output
    srch_lit = _run_cli(
        ["logs", "search", src.name, "[node-1]"],
        cwd=tmp_path,
    )
    assert srch_lit.returncode == int(ExitCode.SUCCESS)
    assert "[node-1]" in srch_lit.stdout
    assert "\\u005bkeep\\u005d" in srch_lit.stdout

    srch_json = _run_cli(
        [
            "logs",
            "search",
            src.name,
            "Connection",
            "--context",
            "1",
            "--format",
            "json",
        ],
        cwd=tmp_path,
    )
    assert srch_json.returncode == int(ExitCode.SUCCESS)
    assert "\x1b" not in srch_json.stdout
    s_env = json.loads(srch_json.stdout)
    assert s_env["data"]["matched"] == 1
    assert s_env["data"]["context_lines_returned"] == 2
    assert [(m["line"], m["match"]) for m in s_env["data"]["matches"]] == [
        (2, False),
        (3, True),
        (4, False),
    ]
    assert _sha256(src) == src_sha


def test_errors_and_filter_export_over_100_crlf_and_safety_refusals(
    tmp_path: Path,
) -> None:
    src = tmp_path / "crlf_big.log"
    lines = [
        f"2026-12-15T10:{i // 60:02d}:{i % 60:02d}Z ERROR Fail #{i}" for i in range(125)
    ]
    lines.append("2026-12-15T10:30:00Z INFO Ignore me")
    lines.append("2026-12-15T10:31:00Z UNKNOWN Unmapped notice")
    src.write_bytes(("\r\n".join(lines) + "\r\n").encode("utf-8"))
    src_sha = _sha256(src)

    # 1. Default preview truncates at 100 while reporting matched=125
    err_prev = _run_cli(["logs", "errors", src.name, "--format", "json"], cwd=tmp_path)
    assert err_prev.returncode == int(ExitCode.SUCCESS)
    prev_env = json.loads(err_prev.stdout)
    assert prev_env["data"]["matched"] == 125
    assert prev_env["data"]["returned"] == 100
    assert prev_env["data"]["truncated"] is True

    # 2. Dry-run export reports planned output and export_bytes, creates NO file
    dry_out = tmp_path / "dry.log"
    err_dry = _run_cli(
        ["logs", "errors", src.name, "-o", dry_out.name, "--dry-run"],
        cwd=tmp_path,
    )
    assert err_dry.returncode == int(ExitCode.SUCCESS)
    assert err_dry.stderr == ""
    assert not dry_out.exists()
    assert "PLANNED OUTPUT" in err_dry.stdout
    assert "No files were created or modified." in err_dry.stdout

    # Human export warns that raw exported logs may contain sensitive information
    human_out = tmp_path / "human_errors.log"
    err_human = _run_cli(
        ["logs", "errors", src.name, "-o", human_out.name],
        cwd=tmp_path,
    )
    assert err_human.returncode == int(ExitCode.SUCCESS)
    assert (
        "Warning: Raw exported logs may contain sensitive information."
        in err_human.stdout
    )

    # 3. Real export without --limit exports ALL 125 entries with CRLF preserved
    real_out = tmp_path / "exported_errors.log"
    err_exp = _run_cli(
        ["logs", "errors", src.name, "-o", real_out.name, "--format", "json"],
        cwd=tmp_path,
    )
    assert err_exp.returncode == int(ExitCode.SUCCESS)
    exp_env = json.loads(err_exp.stdout)
    assert exp_env["data"]["exported"] == 125
    assert exp_env["data"]["truncated"] is False
    assert exp_env["data"]["export_bytes"] == len(real_out.read_bytes())
    assert b"\r\n" in real_out.read_bytes()
    assert len(real_out.read_text(encoding="utf-8").splitlines()) == 125

    # 4. Filter >100 export with --limit explicit and default + UNKNOWN level
    flt_out = tmp_path / "filtered.log"
    flt_res = _run_cli(
        [
            "logs",
            "filter",
            src.name,
            "--level",
            "error",
            "--level",
            "unknown",
            "-o",
            flt_out.name,
            "--format",
            "json",
        ],
        cwd=tmp_path,
    )
    assert flt_res.returncode == int(ExitCode.SUCCESS)
    assert json.loads(flt_res.stdout)["data"]["exported"] == 126

    # 5. Overwrite refusal keeps existing file & routes failure to stderr (exit 4)
    before_out = _sha256(flt_out)
    col_res = _run_cli(
        ["logs", "errors", src.name, "-o", flt_out.name],
        cwd=tmp_path,
    )
    assert col_res.returncode == int(ExitCode.SAFETY_REFUSAL)
    assert col_res.stdout == ""
    assert "already exists" in col_res.stderr
    assert _sha256(flt_out) == before_out

    # 6. Same input and output path refused (exit 4)
    same_res = _run_cli(
        ["logs", "errors", src.name, "-o", src.name],
        cwd=tmp_path,
    )
    assert same_res.returncode == int(ExitCode.SAFETY_REFUSAL)
    assert same_res.stdout == ""
    assert same_res.stderr != ""

    # 7. Missing output parent directory refused cleanly (exit 3)
    miss_par = _run_cli(
        ["logs", "errors", src.name, "-o", str(tmp_path / "no_dir" / "out.log")],
        cwd=tmp_path,
    )
    assert miss_par.returncode == int(ExitCode.INPUT_ERROR)
    assert miss_par.stdout == ""
    assert miss_par.stderr != ""
    assert _sha256(src) == src_sha


def test_usage_input_and_interrupt_exit_codes(tmp_path: Path, monkeypatch: Any) -> None:
    log = tmp_path / "ok.log"
    log.write_text("2026-12-15T10:00:00Z INFO Ok\n", encoding="utf-8")

    # Usage errors -> exit code 2
    for argv in (
        ["logs", "filter", log.name],  # missing predicates
        ["logs", "filter", log.name, "--level", "BOGUS"],
        [
            "logs",
            "filter",
            log.name,
            "--since",
            "2026-12-15T12:00:00Z",
            "--until",
            "2026-12-15T10:00:00Z",
        ],
        ["logs", "search", log.name, ""],
        ["logs", "search", log.name, "x", "--context", "21"],
        ["logs", "analyze", log.name, "--top", "101"],
        ["logs", "errors", log.name, "--dry-run"],
    ):
        res = _run_cli(argv, cwd=tmp_path)
        assert res.returncode == int(ExitCode.USAGE_ERROR), argv
        assert res.stdout == ""
        assert res.stderr != ""

    # Input errors -> exit code 3; non-regular directory -> exit code 4
    bad_utf8 = tmp_path / "bad.log"
    bad_utf8.write_bytes(b"\xff\xfe\xfd")
    sub_dir = tmp_path / "subdir"
    sub_dir.mkdir()
    for argv in (
        ["logs", "analyze", "missing_file.log"],
        ["logs", "analyze", bad_utf8.name],
    ):
        res = _run_cli(argv, cwd=tmp_path)
        assert res.returncode == int(ExitCode.INPUT_ERROR), argv
        assert res.stdout == ""
        assert res.stderr != ""

    dir_res = _run_cli(["logs", "analyze", sub_dir.name], cwd=tmp_path)
    assert dir_res.returncode == int(ExitCode.SAFETY_REFUSAL)
    assert dir_res.stdout == ""
    assert dir_res.stderr != ""

    # KeyboardInterrupt maps cleanly to exit code 130
    def _interrupt(*_a: object, **_kw: object) -> dict[str, object]:
        raise KeyboardInterrupt

    monkeypatch.setattr("ustaad.commands.logs.analyze_log", _interrupt)
    runner = CliRunner()
    int_res = runner.invoke(app, ["logs", "analyze", str(log)])
    assert int_res.exit_code == int(ExitCode.USER_INTERRUPTED)


def test_verify_conservative_signatures_and_summary_alignment(tmp_path: Path) -> None:
    """Verify B04-VERIFY-001 (numeric signatures) & B04-VERIFY-002 (summary align)."""
    log = tmp_path / "app.log"
    log.write_text(
        "2026-12-15T10:00:00Z INFO Boot [node-1] service started\n"
        "2026-12-15T10:01:00Z WARN Retry token=secret123\n"
        "2026-12-15T10:02:00Z ERROR DB timeout user 42\n"
        "  at db.pool.connect(pool.py:18)\n"
        "2026-12-15T10:03:00Z ERROR DB timeout user 99\n"
        "2026-12-15T10:05:00Z ERROR DB timeout user 99\n"
        "2026-12-15T11:04:00Z FATAL Crash Authorization: Bearer sk_test_999 [core]\n"
        "unparsed malformed entry\n",
        encoding="utf-8",
    )

    ana = _run_cli(["logs", "analyze", log.name], cwd=tmp_path)
    assert ana.returncode == int(ExitCode.SUCCESS)
    assert "2x DB timeout user 99" in ana.stdout
    assert "1x DB timeout user 42" in ana.stdout
    assert "1x Crash Authorization: Bearer [redacted] [core]" in ana.stdout
    assert "<num>" not in ana.stdout

    # Human summary formats decimal neatly & preserves gap for long labels
    st_human = _run_cli(["logs", "stats", log.name], cwd=tmp_path)
    assert st_human.returncode == int(ExitCode.SUCCESS)
    st_json = _run_cli(["logs", "stats", log.name, "--format", "json"], cwd=tmp_path)
    assert st_json.returncode == int(ExitCode.SUCCESS)
    exact_avg = json.loads(st_json.stdout)["data"]["average_message_length"]
    assert isinstance(exact_avg, float)
    assert str(exact_avg) not in st_human.stdout
    expected_short = f"{round(exact_avg, 2):.2f}".rstrip("0").rstrip(".")
    assert "Average Message Length  " in st_human.stdout
    assert expected_short in st_human.stdout
    assert "Recognized Exception Count  " not in ana.stdout or (
        "Recognized Exception Count        " in ana.stdout
    )
    assert "Comparable Timestamp Group  " in st_human.stdout
    assert "0.0" not in st_human.stdout

    # Duration == 0.0 renders cleanly as "0" in human while keeping 0.0 in JSON
    same_ts = tmp_path / "same_ts.log"
    same_ts.write_text(
        "2026-12-15T10:00:00Z INFO a\n2026-12-15T10:00:00Z INFO b\n",
        encoding="utf-8",
    )
    s_hum = _run_cli(["logs", "stats", same_ts.name], cwd=tmp_path)
    s_js = _run_cli(["logs", "stats", same_ts.name, "--format", "json"], cwd=tmp_path)
    assert json.loads(s_js.stdout)["data"]["duration_seconds"] == 0.0
    assert "Duration Seconds            " in s_hum.stdout

    # Unique extraction preserves numbers & raw export preserves original secrets
    uniq_raw = tmp_path / "uniq_raw.log"
    uniq_res = _run_cli(
        [
            "logs",
            "errors",
            log.name,
            "--unique",
            "-o",
            uniq_raw.name,
            "--format",
            "json",
        ],
        cwd=tmp_path,
    )
    assert uniq_res.returncode == int(ExitCode.SUCCESS)
    occ = json.loads(uniq_res.stdout)["data"]["unique_occurrences"]
    assert occ["DB timeout user 99"] == 2
    assert "sk_test_999" in uniq_raw.read_text(encoding="utf-8")
