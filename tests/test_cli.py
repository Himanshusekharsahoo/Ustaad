"""CLI and entry-point behavioral tests via real subprocesses and in-process runner."""

from __future__ import annotations

import io
import os
import re
import subprocess
from pathlib import Path
from typing import cast
from unittest.mock import patch

from rich.console import Console
from tests._cli_helpers import python_executable, ustaad_executable
from typer.testing import CliRunner

import ustaad
from ustaad import __main__ as ustaad_main
from ustaad.cli import app, should_use_color
from ustaad.exit_codes import ExitCode
from ustaad.presentation.welcome import render_welcome

ANSI_ESCAPE_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
runner = CliRunner()


def _cli_executable() -> Path:
    """Locate the console script in this interpreter's installation scheme."""
    return ustaad_executable()


def _run_cli(
    args: list[str], *, cwd: Path | None = None
) -> subprocess.CompletedProcess[str]:
    """Invoke the installed ustaad executable in a non-interactive subprocess."""
    env = os.environ.copy()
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


def _run_module(
    args: list[str], *, cwd: Path | None = None
) -> subprocess.CompletedProcess[str]:
    """Invoke ``python -m ustaad`` in a non-interactive subprocess."""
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


def test_help_behaviour_and_stream_separation(tmp_path: Path) -> None:
    """Both entry points return 0, display identity, and emit clean stdout."""
    exe_res = _run_cli(["--help"], cwd=tmp_path)
    mod_res = _run_module(["--help"], cwd=tmp_path)

    for res in (exe_res, mod_res):
        assert res.returncode == int(ExitCode.SUCCESS)
        assert "USTAAD" in res.stdout
        assert "Everyday Developer Companion" in res.stdout
        assert "USAGE" in res.stdout
        assert "AVAILABLE COMMANDS" in res.stdout
        assert "interactive" in res.stdout
        assert "--version" in res.stdout
        assert res.stderr == ""
        assert not ANSI_ESCAPE_RE.search(res.stdout)


def test_version_behaviour_equivalence(tmp_path: Path) -> None:
    """Both entry points print the identical version string for --version and -V."""
    expected = f"ustaad {ustaad.__version__}"
    for flag in ("--version", "-V"):
        exe_res = _run_cli([flag], cwd=tmp_path)
        mod_res = _run_module([flag], cwd=tmp_path)

        assert exe_res.returncode == int(ExitCode.SUCCESS)
        assert mod_res.returncode == int(ExitCode.SUCCESS)
        assert exe_res.stdout.strip() == expected
        assert mod_res.stdout.strip() == expected
        assert exe_res.stderr == ""
        assert mod_res.stderr == ""
        assert not ANSI_ESCAPE_RE.search(exe_res.stdout)


def test_no_args_behaviour_is_deterministic(tmp_path: Path) -> None:
    """Running ustaad without arguments prints the branded welcome cleanly."""
    exe_res = _run_cli([], cwd=tmp_path)
    mod_res = _run_module([], cwd=tmp_path)

    assert exe_res.returncode == int(ExitCode.SUCCESS)
    assert mod_res.returncode == int(ExitCode.SUCCESS)
    assert "██" in exe_res.stdout or "USTAAD" in exe_res.stdout
    assert "Your Everyday Developer Companion." in exe_res.stdout
    assert "QUICK START" in exe_res.stdout
    assert exe_res.stdout == mod_res.stdout
    assert exe_res.stderr == ""


def test_unknown_option_returns_exit_2(tmp_path: Path) -> None:
    """Unknown CLI flags report diagnostic errors and return exit code 2."""
    exe_res = _run_cli(["--unknown-option"], cwd=tmp_path)
    mod_res = _run_module(["--unknown-option"], cwd=tmp_path)

    for res in (exe_res, mod_res):
        assert res.returncode == int(ExitCode.USAGE_ERROR)
        assert res.stdout == ""
        assert "--unknown-option" in res.stderr
        assert not ANSI_ESCAPE_RE.search(res.stderr)


def test_nonexistent_command_returns_exit_2(tmp_path: Path) -> None:
    """Unknown commands report diagnostic errors and return exit code 2."""
    exe_res = _run_cli(["nonexistent-command"], cwd=tmp_path)
    mod_res = _run_module(["nonexistent-command"], cwd=tmp_path)

    for res in (exe_res, mod_res):
        assert res.returncode == int(ExitCode.USAGE_ERROR)
        assert res.stdout == ""
        assert "nonexistent-command" in res.stderr
        assert not ANSI_ESCAPE_RE.search(res.stderr)


def test_inprocess_cli_callbacks_and_color_handling() -> None:
    """In-process Typer runner covers version, help, errors, and TTY color rules."""
    ver_res = runner.invoke(app, ["--version"])
    assert ver_res.exit_code == int(ExitCode.SUCCESS)
    assert ver_res.output.strip() == f"ustaad {ustaad.__version__}"

    no_arg_res = runner.invoke(app, [])
    assert no_arg_res.exit_code == int(ExitCode.SUCCESS)
    assert "Your Everyday Developer Companion." in no_arg_res.output

    bad_res = runner.invoke(app, ["--unknown-option"])
    assert bad_res.exit_code == int(ExitCode.USAGE_ERROR)

    class _FakeTty(io.StringIO):
        def isatty(self) -> bool:
            return True

    tty_stream = _FakeTty()
    non_tty_stream = io.StringIO()

    with patch.dict(os.environ, {}, clear=False):
        os.environ.pop("NO_COLOR", None)
        assert should_use_color(tty_stream) is True
        assert should_use_color(non_tty_stream) is False

    with patch.dict(os.environ, {"NO_COLOR": "1"}, clear=False):
        assert should_use_color(tty_stream) is False


def test_module_main_invokes_app_cleanly() -> None:
    """Calling ustaad.__main__.main delegates to Typer app with prog_name='ustaad'."""
    with patch("ustaad.__main__.app") as mock_app:
        ustaad_main.main()
        mock_app.assert_called_once_with(prog_name="ustaad")


def test_registered_command_bypasses_root_help() -> None:
    with patch.object(app, "registered_commands", []):

        @app.command()
        def probe() -> None:
            print("dispatched")

        result = runner.invoke(app, ["probe"])
        assert result.exit_code == 0
        assert result.output.strip() == "dispatched"


def test_welcome_responsive_and_encoding_fallback() -> None:
    class Stream(io.StringIO):
        encoding = "ascii"

    full = io.StringIO()
    render_welcome(ustaad.__version__, stream=full, width=80)
    assert "███████" in full.getvalue()
    assert "ustaad --help       Explore available commands" in full.getvalue()

    narrow = io.StringIO()
    render_welcome(ustaad.__version__, stream=narrow, width=35)
    assert "USTAAD" in narrow.getvalue()
    assert "Explore available commands" in narrow.getvalue()
    assert max(map(len, narrow.getvalue().splitlines())) <= 56

    fallback = Stream()
    render_welcome(ustaad.__version__, stream=fallback, width=80)
    assert "USTAAD" in fallback.getvalue()
    assert "█" not in fallback.getvalue()
    assert "\x1b" not in fallback.getvalue()


def test_welcome_emits_cyan_styles_on_color_capable_terminal() -> None:
    class Stream(io.StringIO):
        encoding = "utf-8"

        def isatty(self) -> bool:
            return True

    stream = Stream()

    def color_console(**kwargs: object) -> Console:
        return Console(
            file=cast(io.StringIO, kwargs["file"]),
            force_terminal=True,
            color_system="truecolor",
            highlight=False,
            soft_wrap=True,
        )

    with patch.dict(os.environ, {"NO_COLOR": ""}, clear=False):
        os.environ.pop("NO_COLOR", None)
        with patch(
            "ustaad.presentation.welcome.Console",
            side_effect=color_console,
        ):
            render_welcome(ustaad.__version__, stream=stream, width=80)
    output = stream.getvalue()
    assert "\x1b[" in output
    assert "#22D3EE" not in output
    assert "Your Everyday Developer Companion." in output
