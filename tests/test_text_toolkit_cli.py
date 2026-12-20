"""Subprocess CLI and JSON tests for all six new Text Toolkit commands."""

from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path

from tests._cli_helpers import python_executable, ustaad_executable

from ustaad.exit_codes import ExitCode

ANSI_ESCAPE_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


def _cli_executable() -> Path:
    return ustaad_executable()


def _run_cli(args: list[str], *, cwd: Path) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["NO_COLOR"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    return subprocess.run(
        [str(_cli_executable()), *args],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
        timeout=30,
    )


def _run_module(args: list[str], *, cwd: Path) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["NO_COLOR"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    return subprocess.run(
        [python_executable(), "-m", "ustaad", *args],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
        timeout=30,
    )


def test_all_six_new_commands_help(tmp_path: Path) -> None:
    for sub in ("diff", "replace", "encoding", "dedupe", "search", "stats"):
        res_exe = _run_cli(["text", sub, "--help"], cwd=tmp_path)
        res_mod = _run_module(["text", sub, "--help"], cwd=tmp_path)
        assert res_exe.returncode == 0
        assert res_mod.returncode == 0
        assert res_exe.stderr == ""
        assert not ANSI_ESCAPE_RE.search(res_exe.stdout)


def test_cli_diff_human_and_json_and_errors(tmp_path: Path) -> None:
    left = tmp_path / "left file.txt"
    right = tmp_path / "right file.txt"
    left.write_bytes(b"line 1\nline 2\nline 3\n")
    right.write_bytes(b"line 1\nline 2 changed\nline 3\nline 4\n")

    res = _run_cli(
        ["text", "diff", "left file.txt", "right file.txt", "--context", "5"],
        cwd=tmp_path,
    )
    assert res.returncode == 0
    assert res.stderr == ""
    assert "DIFF" in res.stdout
    assert "+line 2 changed" in res.stdout

    res_json = _run_cli(
        ["text", "diff", "left file.txt", "right file.txt", "--format", "json"],
        cwd=tmp_path,
    )
    assert res_json.returncode == 0
    assert res_json.stderr == ""
    payload = json.loads(res_json.stdout)
    assert payload["command_id"] == "text.diff"
    assert payload["data"]["identical"] is False
    assert payload["data"]["added_lines"] == 2
    assert payload["data"]["removed_lines"] == 1

    # Identical under --ignore-whitespace
    (tmp_path / "ws.txt").write_bytes(b"line   1\r\nline 2\r\n")
    (tmp_path / "ws2.txt").write_bytes(b"line 1\nline 2\n")
    res_ws = _run_cli(
        ["text", "diff", "ws.txt", "ws2.txt", "--ignore-whitespace"], cwd=tmp_path
    )
    assert res_ws.returncode == 0
    assert "Files are identical." in res_ws.stdout

    # Missing file -> exit 3 on stderr, empty stdout
    res_miss = _run_cli(["text", "diff", "left file.txt", "absent.txt"], cwd=tmp_path)
    assert res_miss.returncode == int(ExitCode.INPUT_ERROR)
    assert res_miss.stdout == ""
    assert "Right file does not exist." in res_miss.stderr


def test_cli_replace_dedupe_and_overwrite_safety(tmp_path: Path) -> None:
    inp = tmp_path / "src.txt"
    orig = b"Old value\r\nold value\r\nOld value\r\n"
    inp.write_bytes(orig)

    # Replace dry-run -> stdout, zero files created
    rep_dry = _run_cli(
        [
            "text",
            "replace",
            "src.txt",
            "--find",
            "old",
            "--replace",
            "new",
            "--ignore-case",
            "-o",
            "rep_dry.txt",
            "--dry-run",
        ],
        cwd=tmp_path,
    )
    assert rep_dry.returncode == 0
    assert rep_dry.stderr == ""
    assert not (tmp_path / "rep_dry.txt").exists()
    assert "[DRY RUN]" in rep_dry.stdout

    # Replace real -> creates output, preserves input
    rep_ok = _run_cli(
        [
            "text",
            "replace",
            "src.txt",
            "--find",
            "Old",
            "--replace",
            "New",
            "-o",
            "rep.txt",
        ],
        cwd=tmp_path,
    )
    assert rep_ok.returncode == 0
    assert rep_ok.stderr == ""
    assert (
        tmp_path / "rep.txt"
    ).read_bytes() == b"New value\r\nold value\r\nNew value\r\n"
    assert inp.read_bytes() == orig

    # Overwrite refusal on replace -> exit 4 on stderr, empty stdout
    rep_ow = _run_cli(
        [
            "text",
            "replace",
            "src.txt",
            "--find",
            "Old",
            "--replace",
            "X",
            "-o",
            "rep.txt",
        ],
        cwd=tmp_path,
    )
    assert rep_ow.returncode == int(ExitCode.SAFETY_REFUSAL)
    assert rep_ow.stdout == ""
    assert "4: output-exists" in rep_ow.stderr

    # Dedupe with --ignore-case
    ded = _run_cli(
        ["text", "dedupe", "src.txt", "--ignore-case", "-o", "ded.txt"],
        cwd=tmp_path,
    )
    assert ded.returncode == 0
    assert ded.stderr == ""
    assert (tmp_path / "ded.txt").read_bytes() == b"Old value\r\n"
    assert inp.read_bytes() == orig

    # Dedupe dry-run & overwrite refusal
    ded_ow = _run_cli(["text", "dedupe", "src.txt", "-o", "ded.txt"], cwd=tmp_path)
    assert ded_ow.returncode == int(ExitCode.SAFETY_REFUSAL)
    assert ded_ow.stdout == ""
    assert "4: output-exists" in ded_ow.stderr


def test_cli_encoding_search_and_stats(tmp_path: Path) -> None:
    inp = tmp_path / "unicode ✨.txt"
    raw = b"Alpha error\nError two\n\x1b[31minjection\n"
    inp.write_bytes(raw)

    # Encoding inspect -> stdout, exit 0
    enc_ins = _run_cli(["text", "encoding", "unicode ✨.txt"], cwd=tmp_path)
    assert enc_ins.returncode == 0
    assert enc_ins.stderr == ""
    assert "Detected BOM" in enc_ins.stdout

    # Encoding convert utf-8 -> utf-16-le -> dry-run & real
    enc_dry = _run_cli(
        [
            "text",
            "encoding",
            "unicode ✨.txt",
            "--from",
            "utf-8",
            "--to",
            "utf-16-le",
            "-o",
            "u16.txt",
            "--dry-run",
        ],
        cwd=tmp_path,
    )
    assert enc_dry.returncode == 0
    assert not (tmp_path / "u16.txt").exists()

    enc_ok = _run_cli(
        [
            "text",
            "encoding",
            "unicode ✨.txt",
            "--from",
            "utf-8",
            "--to",
            "utf-16-le",
            "-o",
            "u16.txt",
        ],
        cwd=tmp_path,
    )
    assert enc_ok.returncode == 0
    assert enc_ok.stderr == ""
    assert (tmp_path / "u16.txt").read_bytes() == b"\xff\xfe" + raw.decode(
        "utf-8"
    ).encode("utf-16-le")

    # Search human escapes control sequence \x1b, --count, and --format json
    srch = _run_cli(
        ["text", "search", "unicode ✨.txt", "--query", "injection"],
        cwd=tmp_path,
    )
    assert srch.returncode == 0
    assert srch.stderr == ""
    assert r"\u001b" in srch.stdout
    assert "\x1b" not in srch.stdout

    srch_cnt = _run_cli(
        [
            "text",
            "search",
            "unicode ✨.txt",
            "--query",
            "error",
            "--ignore-case",
            "--count",
        ],
        cwd=tmp_path,
    )
    assert srch_cnt.returncode == 0
    assert "MATCHES" not in srch_cnt.stdout
    assert "Occurrences" in srch_cnt.stdout

    srch_json = _run_cli(
        ["text", "search", "unicode ✨.txt", "--query", "error", "--format", "json"],
        cwd=tmp_path,
    )
    assert srch_json.returncode == 0
    s_obj = json.loads(srch_json.stdout)
    assert s_obj["data"]["matching_lines"] == 1
    assert s_obj["data"]["occurrences"] == 1

    # Stats human and JSON
    st_hum = _run_cli(["text", "stats", "unicode ✨.txt"], cwd=tmp_path)
    assert st_hum.returncode == 0
    assert st_hum.stderr == ""
    assert "Longest line" in st_hum.stdout

    st_json = _run_cli(
        ["text", "stats", "unicode ✨.txt", "--format", "json"], cwd=tmp_path
    )
    assert st_json.returncode == 0
    st_obj = json.loads(st_json.stdout)
    assert st_obj["data"]["total_lines"] == 3
    assert st_obj["data"]["lf_lines"] == 3
    assert st_obj["data"]["has_final_newline"] is True

    # Invalid format -> usage error 2 on stderr, empty stdout
    bad_fmt = _run_cli(
        ["text", "stats", "unicode ✨.txt", "--format", "xml"], cwd=tmp_path
    )
    assert bad_fmt.returncode == int(ExitCode.USAGE_ERROR)
    assert bad_fmt.stdout == ""
    assert bad_fmt.stderr


def test_inprocess_cli_all_six_new_commands(tmp_path: Path) -> None:
    from typer.testing import CliRunner

    from ustaad.cli import app

    runner = CliRunner()
    a = tmp_path / "a.txt"
    b = tmp_path / "b.txt"
    a.write_bytes(b"hello\nworld\nhello\n")
    b.write_bytes(b"hello\nearth\nhello\n")

    assert (
        runner.invoke(
            app, ["text", "diff", str(a), str(b), "--format", "json"]
        ).exit_code
        == 0
    )
    assert (
        runner.invoke(
            app,
            [
                "text",
                "replace",
                str(a),
                "--find",
                "hello",
                "--replace",
                "hi",
                "-o",
                str(tmp_path / "rep_ip.txt"),
            ],
        ).exit_code
        == 0
    )
    assert runner.invoke(app, ["text", "encoding", str(a)]).exit_code == 0
    assert (
        runner.invoke(
            app,
            ["text", "dedupe", str(a), "-o", str(tmp_path / "ded_ip.txt")],
        ).exit_code
        == 0
    )
    assert (
        runner.invoke(
            app, ["text", "search", str(a), "--query", "hello", "--count"]
        ).exit_code
        == 0
    )
    assert (
        runner.invoke(app, ["text", "stats", str(a), "--format", "json"]).exit_code == 0
    )
