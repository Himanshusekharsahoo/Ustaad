"""CLI integration tests for ``ustaad text normalize``."""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

from tests._cli_helpers import python_executable, ustaad_executable

from ustaad.cli import compose
from ustaad.exit_codes import ExitCode

ANSI_ESCAPE_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


def _cli_executable() -> Path:
    return ustaad_executable()


def _run_cli(
    args: list[str], *, cwd: Path, no_color: bool = False
) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    if no_color:
        env["NO_COLOR"] = "1"
    else:
        env.pop("NO_COLOR", None)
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
    env.pop("NO_COLOR", None)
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


def test_text_toolkit_and_normalize_help_discovery(tmp_path: Path) -> None:
    assert [k for k in compose().entries if k.startswith("text.")] == [
        "text.dedupe",
        "text.diff",
        "text.encoding",
        "text.normalize",
        "text.replace",
        "text.search",
        "text.stats",
    ]

    root_help = _run_cli(["--help"], cwd=tmp_path)
    assert root_help.returncode == int(ExitCode.SUCCESS)
    assert "text" in root_help.stdout
    assert "Text processing utilities" in root_help.stdout
    for subcmd in ("diff", "replace", "encoding", "dedupe", "search", "stats"):
        assert subcmd not in root_help.stdout

    text_help = _run_cli(["text", "--help"], cwd=tmp_path)
    assert text_help.returncode == int(ExitCode.SUCCESS)
    assert not ANSI_ESCAPE_RE.search(text_help.stdout)
    for subcmd in (
        "normalize",
        "diff",
        "replace",
        "encoding",
        "dedupe",
        "search",
        "stats",
    ):
        assert subcmd in text_help.stdout

    norm_exe = _run_cli(["text", "normalize", "--help"], cwd=tmp_path)
    norm_mod = _run_module(["text", "normalize", "--help"], cwd=tmp_path)
    for res in (norm_exe, norm_mod):
        assert res.returncode == int(ExitCode.SUCCESS)
        assert "--output" in res.stdout
        assert "--remove-blank-lines" in res.stdout
        assert "--trim-trailing-whitespace" in res.stdout
        assert "--line-ending" in res.stdout
        assert "--dry-run" in res.stdout
        assert not ANSI_ESCAPE_RE.search(res.stdout)


def test_cli_and_module_real_normalization_and_dry_run(tmp_path: Path) -> None:
    inp = tmp_path / "input.txt"
    original = (
        b"Hello World  \r\n"
        b"\r\n"
        b"\r\n"
        b"Welcome to Ustaad.\t\r\n"
        b"\r\n"
        b"    Indentation must remain unchanged.\r\n"
        b"\r\n"
        b"\r\n"
        b"Thank you.\r\n"
    )
    inp.write_bytes(original)

    # Dry-run creates nothing
    dry_out = tmp_path / "dry.txt"
    dry_res = _run_cli(
        [
            "text",
            "normalize",
            "input.txt",
            "--remove-blank-lines",
            "-o",
            "dry.txt",
            "--dry-run",
        ],
        cwd=tmp_path,
    )
    assert dry_res.returncode == int(ExitCode.SUCCESS)
    assert dry_res.stderr == ""
    assert not dry_out.exists()
    assert inp.read_bytes() == original
    assert "[DRY RUN]" in dry_res.stdout
    assert "PLANNED OUTPUT" in dry_res.stdout
    assert "No files were created or modified." in dry_res.stdout
    assert not ANSI_ESCAPE_RE.search(dry_res.stdout)

    # Executable combined normalization
    out1 = tmp_path / "output.txt"
    res1 = _run_cli(
        [
            "text",
            "normalize",
            "input.txt",
            "--remove-blank-lines",
            "--trim-trailing-whitespace",
            "--line-ending",
            "lf",
            "-o",
            "output.txt",
        ],
        cwd=tmp_path,
        no_color=True,
    )
    assert res1.returncode == int(ExitCode.SUCCESS)
    assert res1.stderr == ""
    assert out1.read_bytes() == (
        b"Hello World\n"
        b"Welcome to Ustaad.\n"
        b"    Indentation must remain unchanged.\n"
        b"Thank you.\n"
    )
    assert inp.read_bytes() == original
    assert "USTAAD / TEXT NORMALIZE" in res1.stdout
    assert "[SUCCESS] Text normalized successfully." in res1.stdout
    assert "Original lines" in res1.stdout
    assert "Blank lines removed" in res1.stdout
    assert "Trailing whitespace" in res1.stdout
    assert "Original input file preserved." in res1.stdout
    assert "Exit code: 0" in res1.stdout
    assert not ANSI_ESCAPE_RE.search(res1.stdout)

    # Module invocation with absolute path and crlf
    out2 = tmp_path / "module_out.txt"
    res2 = _run_module(
        [
            "text",
            "normalize",
            str(inp),
            "--remove-blank-lines",
            "--line-ending",
            "crlf",
            "-o",
            str(out2),
        ],
        cwd=tmp_path,
    )
    assert res2.returncode == int(ExitCode.SUCCESS)
    assert out2.read_bytes() == (
        b"Hello World  \r\n"
        b"Welcome to Ustaad.\t\r\n"
        b"    Indentation must remain unchanged.\r\n"
        b"Thank you.\r\n"
    )
    assert inp.read_bytes() == original


def test_cli_error_exit_codes_and_diagnostics(tmp_path: Path) -> None:
    inp = tmp_path / "input.txt"
    inp.write_bytes(b"a\n\nb\n")
    existing = tmp_path / "existing.txt"
    existing.write_bytes(b"preserve")

    # Missing arguments / unknown option -> 2
    assert _run_cli(["text", "normalize"], cwd=tmp_path).returncode == int(
        ExitCode.USAGE_ERROR
    )
    assert _run_cli(
        ["text", "normalize", "input.txt", "--remove-blank-lines"], cwd=tmp_path
    ).returncode == int(ExitCode.USAGE_ERROR)
    assert _run_cli(
        ["text", "normalize", "input.txt", "-o", "o.txt", "--bogus"], cwd=tmp_path
    ).returncode == int(ExitCode.USAGE_ERROR)
    assert _run_cli(["text", "diff"], cwd=tmp_path).returncode == int(
        ExitCode.USAGE_ERROR
    )

    # No effective operation -> 2 on stderr, empty stdout
    no_op = _run_cli(["text", "normalize", "input.txt", "-o", "o.txt"], cwd=tmp_path)
    assert no_op.returncode == int(ExitCode.USAGE_ERROR)
    assert no_op.stdout == ""
    assert "No normalization operation selected." in no_op.stderr

    # Invalid --line-ending -> 2 on stderr, empty stdout
    bad_eol = _run_cli(
        ["text", "normalize", "input.txt", "--line-ending", "invalid", "-o", "o.txt"],
        cwd=tmp_path,
    )
    assert bad_eol.returncode == int(ExitCode.USAGE_ERROR)
    assert bad_eol.stdout == ""
    assert "Invalid line ending mode." in bad_eol.stderr

    # Missing input -> 3 on stderr, empty stdout
    missing = _run_cli(
        ["text", "normalize", "missing.txt", "--remove-blank-lines", "-o", "o.txt"],
        cwd=tmp_path,
    )
    assert missing.returncode == int(ExitCode.INPUT_ERROR)
    assert missing.stdout == ""
    assert "Input file does not exist." in missing.stderr

    # Existing output -> 4 on stderr, empty stdout
    conflict = _run_cli(
        [
            "text",
            "normalize",
            "input.txt",
            "--remove-blank-lines",
            "-o",
            "existing.txt",
        ],
        cwd=tmp_path,
    )
    assert conflict.returncode == int(ExitCode.SAFETY_REFUSAL)
    assert conflict.stdout == ""
    assert "Output file already exists. Refusing to overwrite." in conflict.stderr
    assert existing.read_bytes() == b"preserve"

    # Same input and output -> 4 on stderr, empty stdout
    same = _run_cli(
        ["text", "normalize", "input.txt", "--remove-blank-lines", "-o", "input.txt"],
        cwd=tmp_path,
    )
    assert same.returncode == int(ExitCode.SAFETY_REFUSAL)
    assert same.stdout == ""
    assert "Input and output paths must be different." in same.stderr
    assert inp.read_bytes() == b"a\n\nb\n"


def test_inprocess_cli_normalize_and_help_rendering(tmp_path: Path) -> None:
    import io
    from typing import cast
    from unittest.mock import patch

    from rich.console import Console
    from typer.testing import CliRunner

    from ustaad.cli import app
    from ustaad.presentation.help import interactive_help_renderable, render_root_help

    runner = CliRunner()
    src = tmp_path / "in.txt"
    dst = tmp_path / "out.txt"
    src.write_bytes(b"a\n\nb\n")

    res = runner.invoke(
        app,
        [
            "text",
            "normalize",
            str(src),
            "--remove-blank-lines",
            "-o",
            str(dst),
        ],
    )
    assert res.exit_code == 0
    assert dst.read_bytes() == b"a\nb\n"

    bad = runner.invoke(app, ["text", "normalize"])
    assert bad.exit_code == int(ExitCode.USAGE_ERROR)

    # Cover render_root_help color, ASCII fallback, and empty commands in-process
    class _ColorTTY(io.StringIO):
        encoding = "utf-8"

        def isatty(self) -> bool:
            return True

    class _AsciiStream(io.StringIO):
        encoding = "ascii"

    empty_buf = _AsciiStream()
    render_root_help(stream=empty_buf, width=40, commands=())
    assert "No utility commands available" in empty_buf.getvalue()
    assert "Offline-first | Cross-platform" in empty_buf.getvalue()

    color_buf = _ColorTTY()

    def _color_console(**kwargs: object) -> Console:
        return Console(
            file=cast(io.StringIO, kwargs["file"]),
            force_terminal=True,
            color_system="truecolor",
            highlight=False,
            soft_wrap=True,
        )

    with patch.dict(os.environ, {}, clear=False):
        os.environ.pop("NO_COLOR", None)
        with patch("ustaad.presentation.help.Console", side_effect=_color_console):
            render_root_help(
                stream=color_buf,
                width=80,
                commands=(("text", "Text processing utilities"),),
            )
    assert "\x1b[" in color_buf.getvalue()

    help_colored = interactive_help_renderable(color=True, width=80)
    assert "USTAAD / HELP" in help_colored.plain


def test_overwrite_refusal_no_duplicate_diagnostic_and_stderr_routing(
    tmp_path: Path,
) -> None:
    import json
    from io import BytesIO
    from unittest.mock import patch

    from ustaad.cli import compose, dispatch
    from ustaad.core import Effect, Mode
    from ustaad.core.contracts import CommandResult, ExecutionContext, Grants, Outcome
    from ustaad.core.registry import CommandDescriptor, Registry

    inp = tmp_path / "input.txt"
    inp.write_bytes(b"hello\n\nworld\n")
    existing = tmp_path / "output.txt"
    existing.write_bytes(b"existing-content")

    # Overwrite refusal renders structured result once on stderr with empty stdout.
    res = _run_cli(
        [
            "text",
            "normalize",
            "input.txt",
            "--remove-blank-lines",
            "-o",
            "output.txt",
        ],
        cwd=tmp_path,
        no_color=True,
    )
    assert res.returncode == int(ExitCode.SAFETY_REFUSAL)
    assert res.stdout == ""
    assert "[ERROR] Output file already exists. Refusing to overwrite." in res.stderr
    assert "4: output-exists" in res.stderr
    assert "Exit code: 4" in res.stderr
    assert "execution failed" not in res.stderr
    assert "\\n" not in res.stdout + res.stderr
    assert existing.read_bytes() == b"existing-content"

    # Quiet mode does not suppress required error diagnostics.
    (tmp_path / "pyproject.toml").touch()
    (tmp_path / ".ustaad.toml").write_text("output.quiet = true\n", encoding="utf-8")
    quiet_err = _run_cli(
        [
            "text",
            "normalize",
            "input.txt",
            "--remove-blank-lines",
            "-o",
            "output.txt",
        ],
        cwd=tmp_path,
        no_color=True,
    )
    assert quiet_err.returncode == int(ExitCode.SAFETY_REFUSAL)
    assert quiet_err.stdout == ""
    assert (
        "[ERROR] Output file already exists. Refusing to overwrite." in quiet_err.stderr
    )
    (tmp_path / ".ustaad.toml").unlink()
    (tmp_path / "pyproject.toml").unlink()

    # Missing input renders structured result once on stderr with empty stdout.
    miss = _run_cli(
        [
            "text",
            "normalize",
            "missing.txt",
            "--remove-blank-lines",
            "-o",
            "new.txt",
        ],
        cwd=tmp_path,
        no_color=True,
    )
    assert miss.returncode == int(ExitCode.INPUT_ERROR)
    assert miss.stdout == ""
    assert "[ERROR] Input file does not exist." in miss.stderr
    assert "execution failed" not in miss.stderr

    # Machine JSON mode: success has valid JSON on stdout & empty stderr;
    # failure preserves JSON envelope on stdout & real-newline diagnostic on stderr.
    def _json_handler(data: object, ctx: ExecutionContext) -> CommandResult:
        _ = ctx
        if data == "fail":
            raise OSError("boom")
        return CommandResult("test.op", results=(Outcome(0, "item", "read"),))

    reg = Registry(
        [
            CommandDescriptor(
                "test",
                "op",
                "JSON test.",
                str,
                _json_handler,
                capabilities=Grants(frozenset({Effect.READ})),
                formats=("human", "json"),
            )
        ]
    )
    out_ok_json, err_ok_json = BytesIO(), BytesIO()
    code_ok_json = dispatch(
        reg,
        "test.op",
        "ok",
        cwd=tmp_path,
        root=tmp_path,
        output=out_ok_json,
        diagnostic=err_ok_json,
        mode=Mode.INSPECT,
        grants=Grants(frozenset({Effect.READ})),
        options={"format": "json"},
    )
    assert code_ok_json == ExitCode.SUCCESS
    assert json.loads(out_ok_json.getvalue())["status"] == "success"
    assert err_ok_json.getvalue() == b""

    out_json, err_json = BytesIO(), BytesIO()
    code_json = dispatch(
        reg,
        "test.op",
        "fail",
        cwd=tmp_path,
        root=tmp_path,
        output=out_json,
        diagnostic=err_json,
        mode=Mode.INSPECT,
        grants=Grants(frozenset({Effect.READ})),
        options={"format": "json"},
    )
    assert code_json == ExitCode.INPUT_ERROR
    assert json.loads(out_json.getvalue())["exit_code"] == int(ExitCode.INPUT_ERROR)
    assert err_json.getvalue() == b"ustaad: execution failed\n"
    assert b"\\n" not in err_json.getvalue()

    # Human rendering failure triggers legitimate fallback diagnostic on stderr.
    out_render_err, err_render_err = BytesIO(), BytesIO()
    with patch(
        "ustaad.cli._render_human_bytes", side_effect=RuntimeError("render-boom")
    ):
        code_render_err = dispatch(
            compose(),
            "text.normalize",
            "bad-request",
            cwd=tmp_path,
            root=tmp_path,
            output=out_render_err,
            diagnostic=err_render_err,
        )
    assert code_render_err == ExitCode.EXTERNAL_FAILURE
    assert out_render_err.getvalue() == b""
    assert err_render_err.getvalue() == b"ustaad: execution failed\n"

    # Human success output-sink failure emits fallback diagnostic on stderr.
    readonly_file = tmp_path / "ro.bin"
    readonly_file.write_bytes(b"")
    with readonly_file.open("rb") as bad_sink:
        err_fallback = BytesIO()
        code_fb = dispatch(
            reg,
            "test.op",
            "ok",
            cwd=tmp_path,
            root=tmp_path,
            output=bad_sink,
            diagnostic=err_fallback,
            mode=Mode.INSPECT,
            grants=Grants(frozenset({Effect.READ})),
        )
    assert code_fb == ExitCode.PARTIAL_FAILURE
    assert err_fallback.getvalue() == b"ustaad: execution failed\n"

    # Failed diagnostic sink is not recursively retried.
    from ustaad.core.reporting import deliver as real_deliver

    deliver_calls: list[bytes] = []
    with (
        readonly_file.open("rb") as bad_diag,
        patch("ustaad.cli.deliver", wraps=real_deliver) as spy_deliver,
    ):
        out_ok = BytesIO()
        code_diag_fail = dispatch(
            compose(),
            "text.normalize",
            "bad-request",
            cwd=tmp_path,
            root=tmp_path,
            output=out_ok,
            diagnostic=bad_diag,
        )
        deliver_calls.extend(call.args[0] for call in spy_deliver.call_args_list)
    assert code_diag_fail == ExitCode.EXTERNAL_FAILURE
    assert out_ok.getvalue() == b""
    assert len(deliver_calls) == 1
    assert b"ustaad: execution failed" not in deliver_calls[0]
