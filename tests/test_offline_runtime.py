"""Observe CPython events after site initialization, not native OS activity."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest
from tests._cli_helpers import python_executable, ustaad_executable

_HOOK = r"""
import os
import sys

def observe(event, args):
    if event == "open":
        _, mode, flags = args
        if not (any(c in (mode or "") for c in "wax+") or
                flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT |
                         os.O_TRUNC | os.O_APPEND)):
            return
    elif not (event.startswith(("socket.", "http.client.", "urllib.", "webbrowser."))
              and event != "socket.__new__") and event not in {
        "subprocess.Popen", "os.system", "os.posix_spawn", "os.exec", "os.fork",
        "os.mkdir", "os.rename", "os.remove", "os.rmdir", "os.startfile",
        "os.link", "os.symlink", "os.truncate"
    }:
        return
    print("BLOCKED", event, file=sys.stderr, flush=True)
    raise RuntimeError(event)

sys.addaudithook(observe)
print("MONITOR", file=sys.stderr, flush=True)
"""


def _run(tmp_path: Path, args: list[str]) -> subprocess.CompletedProcess[str]:
    hook = tmp_path / "hook"
    hook.mkdir(exist_ok=True)
    (hook / "sitecustomize.py").write_text(_HOOK, encoding="utf-8")
    home = tmp_path / "home"
    work = tmp_path / "work"
    home.mkdir(exist_ok=True)
    work.mkdir(exist_ok=True)
    env = {
        k: os.environ[k]
        for k in ("PATH", "SYSTEMROOT", "WINDIR", "COMSPEC", "LANG")
        if k in os.environ
    }
    for key in (
        "HOME",
        "USERPROFILE",
        "APPDATA",
        "LOCALAPPDATA",
        "WIN_PD_OVERRIDE_LOCAL_APPDATA",
        "XDG_CONFIG_HOME",
        "XDG_STATE_HOME",
        "XDG_DATA_HOME",
        "XDG_CACHE_HOME",
        "TEMP",
        "TMP",
        "TMPDIR",
    ):
        env[key] = str(home)
    env.update(
        PYTHONPATH=str(hook),
        PYTHONDONTWRITEBYTECODE="1",
        PYTHONIOENCODING="utf-8",
        PYTHONNOUSERSITE="1",
        NO_COLOR="1",
    )
    proc = subprocess.run(
        args, cwd=work, env=env, capture_output=True, encoding="utf-8", timeout=30
    )
    assert proc.stderr.splitlines().count("MONITOR") == 1, proc.stderr
    assert not list(home.iterdir())
    assert not list(work.iterdir())
    return proc


@pytest.mark.parametrize(
    ("event", "operation"),
    [
        ("socket.getaddrinfo", "socket.getaddrinfo('127.0.0.1', 1)"),
        ("socket.connect", "socket.socket().connect(('127.0.0.1', 1))"),
        ("subprocess.Popen", "subprocess.run([sys.executable, '-V'])"),
        ("os.system", "os.system('echo probe')"),
        ("open", "open('probe','w')"),
        ("open", "os.open('probe',os.O_CREAT | os.O_WRONLY)"),
        ("os.mkdir", "os.mkdir('probe')"),
        ("os.remove", "os.remove('absent')"),
        ("os.rename", "os.rename('absent','probe')"),
    ],
)
def test_monitor_blocks(tmp_path: Path, event: str, operation: str) -> None:
    code = "import os, socket, subprocess, sys; " + operation
    result = _run(tmp_path, [python_executable(), "-c", code])
    assert result.returncode != 0
    assert f"BLOCKED {event}" in result.stderr.splitlines()
    assert result.stderr.rstrip().endswith(f"RuntimeError: {event}")


def test_offline_runtime(tmp_path: Path) -> None:
    py = python_executable()
    cli = ustaad_executable()
    for module in ("ustaad", "ustaad.cli", "ustaad.config", "platformdirs"):
        result = _run(tmp_path, [py, "-c", f"import {module}"])
        assert result.returncode == 0
        assert result.stderr == "MONITOR\n"
        assert not result.stdout
    for prefix in ([str(cli)], [py, "-m", "ustaad"]):
        for args, expected in [
            (["--help"], 0),
            (["--version"], 0),
            (["-V"], 0),
            ([], 0),
            (["--unknown-option"], 2),
            (["nonexistent-command"], 2),
        ]:
            result = _run(tmp_path, [*prefix, *args])
            assert result.returncode == expected, result.stderr
            assert "BLOCKED" not in result.stderr
            assert "\x1b" not in result.stdout + result.stderr
            if expected:
                assert not result.stdout
                assert args[0] in result.stderr
            else:
                assert result.stdout
                assert result.stderr == "MONITOR\n"


def test_offline_configuration(tmp_path: Path):
    settings = tmp_path / "explicit.toml"
    settings.write_text("output.format='json'")
    script = """
import sys
from pathlib import Path
from ustaad.cli import dispatch
from ustaad.config import locations
from ustaad.core.contracts import CommandResult
from ustaad.core.registry import Registry,CommandDescriptor
from ustaad.core import Mode
def check(data,ctx):
    assert ctx.format=='json'
    return CommandResult(ctx.command_id)
reg=Registry([CommandDescriptor('test','inspect','fixture',str,check,formats=('json',))])
cwd=Path.cwd()
assert locations()[0].is_relative_to(cwd.parent/'home')
raise SystemExit(dispatch(reg,'test.inspect',None,cwd=cwd,root=cwd.parent,
    explicit=cwd.parent/'explicit.toml',output=sys.stdout.buffer,
    diagnostic=sys.stderr.buffer,mode=Mode.PREVIEW))
"""
    result = _run(tmp_path, [sys.executable, "-c", script])
    assert result.returncode == 0, result.stderr
    assert result.stderr == "MONITOR\n" and '"status":"preview"' in result.stdout
