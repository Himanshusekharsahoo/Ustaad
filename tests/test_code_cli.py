"""CLI integration, subprocess stream, and JSON envelope tests for Code Toolkit."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
from pathlib import Path

from tests._cli_helpers import python_executable, ustaad_executable

from ustaad.cli import compose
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


def _snapshot(root: Path) -> dict[str, str]:
    return {
        p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


def test_code_command_discovery_and_help(tmp_path: Path) -> None:
    entries = set(compose().entries)
    expected = {
        "code.stats",
        "code.languages",
        "code.largest",
        "code.tree",
        "code.todos",
    }
    assert expected <= entries
    assert len(entries) == 115

    root_help = _run_cli(["--help"], cwd=tmp_path)
    assert root_help.returncode == int(ExitCode.SUCCESS)
    assert "code" in root_help.stdout

    code_help = _run_cli(["code", "--help"], cwd=tmp_path)
    assert code_help.returncode == int(ExitCode.SUCCESS)
    for sub in ("stats", "languages", "largest", "tree", "todos"):
        assert sub in code_help.stdout
        sub_exe = _run_cli(["code", sub, "--help"], cwd=tmp_path)
        sub_mod = _run_module(["code", sub, "--help"], cwd=tmp_path)
        assert sub_exe.returncode == int(ExitCode.SUCCESS)
        assert sub_mod.returncode == int(ExitCode.SUCCESS)


def test_all_five_code_commands_cli_subprocess_and_read_only(
    tmp_path: Path,
) -> None:
    proj = tmp_path / "sample repo [v1]"
    proj.mkdir()
    src = proj / "src"
    src.mkdir()
    (src / "app.py").write_text(
        "# TODO: wire metrics FIXME: check timeout\n"
        "def run() -> int:\n"
        "    # Authorization: Bearer topsecret123\n"
        "    token = 'TODO: ignore inside string'\n"
        "    return len(token)\n",
        encoding="utf-8",
    )
    (src / "util.ts").write_text(
        "// TODO: type guard\nexport const x = `// inside template`;\n",
        encoding="utf-8",
    )
    (proj / "Dockerfile").write_text(
        "# base image\nFROM python:3.12-slim\n", encoding="utf-8"
    )
    (proj / "notes.txt").write_text("plain text unknown\n", encoding="utf-8")

    before = _snapshot(proj)

    # 1. code stats (human & json)
    st_human = _run_cli(["code", "stats", str(proj)], cwd=tmp_path)
    assert st_human.returncode == int(ExitCode.SUCCESS)
    assert st_human.stderr == ""
    assert "USTAAD / CODE STATS" in st_human.stdout
    assert "Analyzed Files" in st_human.stdout

    st_json = _run_cli(["code", "stats", str(proj), "--format", "json"], cwd=tmp_path)
    assert st_json.returncode == int(ExitCode.SUCCESS)
    assert st_json.stderr == ""
    st_env = json.loads(st_json.stdout)
    assert st_env["command_id"] == "code.stats"
    assert st_env["data"]["analyzed_files"] == 3
    assert st_env["data"]["unknown_files"] == 1
    assert st_env["data"]["complete"] is True

    # 2. code languages (--by lines vs files)
    lg_res = _run_cli(
        ["code", "languages", str(proj), "--by", "lines", "--format", "json"],
        cwd=tmp_path,
    )
    assert lg_res.returncode == int(ExitCode.SUCCESS)
    assert lg_res.stderr == ""
    lg_env = json.loads(lg_res.stdout)
    assert lg_env["data"]["rank_metric_meaning"] == "code_lines"
    assert [row["id"] for row in lg_env["data"]["languages"]] == [
        "python",
        "dockerfile",
        "typescript",
    ]

    # 3. code largest (--top 1 --format json)
    big_res = _run_cli(
        [
            "code",
            "largest",
            str(proj),
            "--top",
            "1",
            "--by",
            "lines",
            "--format",
            "json",
        ],
        cwd=tmp_path,
    )
    assert big_res.returncode == int(ExitCode.SUCCESS)
    big_env = json.loads(big_res.stdout)
    assert big_env["data"]["qualifying_files"] == 3
    assert big_env["data"]["returned_files"] == 1
    assert big_env["data"]["truncated"] is True
    assert big_env["data"]["files"][0]["path"] == "src/app.py"

    # 4. code tree (--ascii, --show-size, --show-lines, --code-only)
    tr_human = _run_cli(
        [
            "code",
            "tree",
            str(proj),
            "--ascii",
            "--show-size",
            "--show-lines",
            "--code-only",
        ],
        cwd=tmp_path,
    )
    assert tr_human.returncode == int(ExitCode.SUCCESS)
    assert tr_human.stderr == ""
    assert "|-- " in tr_human.stdout or "`-- " in tr_human.stdout
    assert "app.py" in tr_human.stdout
    assert "notes.txt" not in tr_human.stdout

    # 5. code todos (single tag & redaction)
    td_res = _run_cli(
        ["code", "todos", str(proj), "--tag", "TODO", "--format", "json"],
        cwd=tmp_path,
    )
    assert td_res.returncode == int(ExitCode.SUCCESS)
    td_env = json.loads(td_res.stdout)
    assert td_env["data"]["matched"] == 2
    assert all("inside string" not in it["text"] for it in td_env["data"]["items"])

    # Verify literal single-file input works for stats and fails with exit 2 for tree
    one_file = _run_cli(
        ["code", "stats", str(src / "app.py"), "--format", "json"], cwd=tmp_path
    )
    assert one_file.returncode == int(ExitCode.SUCCESS)
    assert json.loads(one_file.stdout)["data"]["analyzed_files"] == 1

    tree_on_file = _run_cli(["code", "tree", str(src / "app.py")], cwd=tmp_path)
    assert tree_on_file.returncode == int(ExitCode.USAGE_ERROR)
    assert tree_on_file.stdout == ""
    assert tree_on_file.stderr != ""

    assert _snapshot(proj) == before


def test_code_cli_stream_separation_and_error_codes(tmp_path: Path) -> None:
    proj = tmp_path / "err_proj"
    proj.mkdir()
    bin_f = proj / "raw.py"
    bin_f.write_bytes(b"\x00\x01\x02")
    long_f = proj / "long.py"
    long_f.write_bytes(b"# " + b"x" * 300_000 + b"\n")

    # Invalid CLI options -> exit 2 on stderr
    for bad_args in (
        ["code", "stats", str(proj), "--lang", "unknownlang"],
        ["code", "languages", str(proj), "--by", "invalid"],
        ["code", "largest", str(proj), "--top", "500"],
        ["code", "todos", str(proj), "--tag", "123bad"],
    ):
        res = _run_cli(bad_args, cwd=tmp_path)
        assert res.returncode == int(ExitCode.USAGE_ERROR)
        assert res.stdout == ""
        assert res.stderr != ""

    # Missing target -> exit 3 on stderr
    missing = _run_cli(["code", "stats", str(tmp_path / "missing")], cwd=tmp_path)
    assert missing.returncode == int(ExitCode.INPUT_ERROR)
    assert missing.stdout == ""
    assert "[ERROR]" in missing.stderr

    # Binary single file -> exit 3 on stderr
    bin_res = _run_cli(["code", "stats", str(bin_f)], cwd=tmp_path)
    assert bin_res.returncode == int(ExitCode.INPUT_ERROR)
    assert bin_res.stdout == ""

    # Oversized physical line on single file -> exit 4 on stderr
    long_res = _run_cli(["code", "stats", str(long_f)], cwd=tmp_path)
    assert long_res.returncode == int(ExitCode.SAFETY_REFUSAL)
    assert long_res.stdout == ""

    # Protected path -> exit 4 on stderr
    (proj / ".git").mkdir()
    prot = _run_cli(["code", "tree", str(proj / ".git")], cwd=tmp_path)
    assert prot.returncode == int(ExitCode.SAFETY_REFUSAL)
    assert prot.stdout == ""


def test_code_cli_inprocess_all_subcommands_and_options(tmp_path: Path) -> None:
    from typer.testing import CliRunner

    from ustaad.cli import app
    from ustaad.exit_codes import ExitCode as Code

    proj = tmp_path / "cli_proj"
    proj.mkdir()
    (proj / ".hidden.py").write_text("# TODO: hidden marker\nx = 1\n", encoding="utf-8")
    (proj / "main.py").write_text(
        "# TODO: main marker\nprint('hi')\n", encoding="utf-8"
    )
    (proj / "helper.ts").write_text("export const a = 1;\n", encoding="utf-8")

    runner = CliRunner()
    # Help shows --include-hidden primary name and --hidden alias
    help_res = runner.invoke(app, ["code", "stats", "--help"])
    assert help_res.exit_code == int(Code.SUCCESS)
    assert "--include-hidden" in help_res.output
    assert "--hidden" in help_res.output

    # Repeatable --lang and --include-hidden + --hidden alias
    res_inc_hidden = runner.invoke(
        app,
        [
            "code",
            "stats",
            str(proj),
            "--lang",
            "python",
            "--lang",
            "typescript",
            "--include-hidden",
            "--no-gitignore",
            "--no-default-excludes",
            "--format",
            "json",
        ],
    )
    assert res_inc_hidden.exit_code == int(Code.SUCCESS)
    assert '"analyzed_files":3' in res_inc_hidden.output
    assert '"ignore_rules_complete":true' in res_inc_hidden.output
    assert '"max_dir_entries_per_directory":' in res_inc_hidden.output

    assert runner.invoke(
        app, ["code", "stats", str(proj), "--lang", "python"]
    ).exit_code == int(Code.SUCCESS)
    assert runner.invoke(
        app,
        [
            "code",
            "stats",
            str(proj),
            "--hidden",
            "--no-gitignore",
            "--no-default-excludes",
            "--format",
            "plain",
        ],
    ).exit_code == int(Code.SUCCESS)
    assert runner.invoke(
        app, ["code", "languages", str(proj), "--by", "files"]
    ).exit_code == int(Code.SUCCESS)
    assert runner.invoke(
        app, ["code", "languages", str(proj), "--by", "bad"]
    ).exit_code == int(Code.USAGE_ERROR)
    assert runner.invoke(
        app,
        [
            "code",
            "largest",
            str(proj),
            "--by",
            "code",
            "--top",
            "2",
            "--min-lines",
            "1",
        ],
    ).exit_code == int(Code.SUCCESS)
    assert runner.invoke(
        app, ["code", "largest", str(proj), "--by", "bad"]
    ).exit_code == int(Code.USAGE_ERROR)
    assert runner.invoke(
        app,
        [
            "code",
            "tree",
            str(proj),
            "--dirs-only",
            "--depth",
            "2",
            "--show-size",
            "--show-lines",
            "--ascii",
            "--code-only",
        ],
    ).exit_code == int(Code.SUCCESS)
    assert runner.invoke(
        app,
        [
            "code",
            "todos",
            str(proj),
            "--tag",
            "TODO",
            "--tag",
            "FIXME",
            "--limit",
            "5",
            "--include",
            "*.py",
            "--include",
            "*.ts",
            "--exclude",
            "none*",
            "--exclude",
            "skip*",
        ],
    ).exit_code == int(Code.SUCCESS)
    assert runner.invoke(
        app, ["code", "todos", str(proj), "--tag", "bad!"]
    ).exit_code == int(Code.USAGE_ERROR)
    assert runner.invoke(
        app, ["code", "stats", str(proj), "--lang", "unknownlang"]
    ).exit_code == int(Code.USAGE_ERROR)


def test_code_cli_diagnostic_paths_and_truncation_warnings(tmp_path: Path) -> None:
    proj = tmp_path / "diag_proj"
    src = proj / "src"
    src.mkdir(parents=True)
    (proj / ".gitignore").write_text("*.gen.py\n", encoding="utf-8")
    (src / "skip.gen.py").write_text("ignored = True\n", encoding="utf-8")
    for idx in range(4):
        (src / f"mod{idx}.py").write_text("x = 1\n" * (idx + 2), encoding="utf-8")

    # Skipped ordinary relative path preserved across human and JSON output
    stats_human = _run_cli(["code", "stats", str(proj)], cwd=tmp_path)
    assert stats_human.returncode == int(ExitCode.SUCCESS)
    assert "Skipped             src/skip.gen.py: gitignore" in stats_human.stdout

    stats_json = _run_cli(
        ["code", "stats", str(proj), "--format", "json"], cwd=tmp_path
    )
    assert stats_json.returncode == int(ExitCode.SUCCESS)
    stats_env = json.loads(stats_json.stdout)
    assert {"item": "src/skip.gen.py", "reason": "gitignore"} in stats_env["skipped"]

    # Both truncation warning and skipped relative path preserved on code largest
    largest_human = _run_cli(["code", "largest", str(proj), "--top", "2"], cwd=tmp_path)
    assert largest_human.returncode == int(ExitCode.SUCCESS)
    assert "Skipped             src/skip.gen.py: gitignore" in largest_human.stdout
    assert "Displayed top 2 of 4 qualifying files." in largest_human.stdout
    assert "WARNINGS\n  [redacted]" not in largest_human.stdout

    largest_json = _run_cli(
        ["code", "largest", str(proj), "--top", "2", "--format", "json"], cwd=tmp_path
    )
    assert largest_json.returncode == int(ExitCode.SUCCESS)
    largest_env = json.loads(largest_json.stdout)
    assert largest_env["warnings"] == ["Displayed top 2 of 4 qualifying files."]
    assert {"item": "src/skip.gen.py", "reason": "gitignore"} in largest_env["skipped"]
