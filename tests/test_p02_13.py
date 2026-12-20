import json
import subprocess
import sys
from io import BytesIO
from pathlib import Path

import pytest
import typer
from typer.testing import CliRunner

from ustaad.cli import compose, dispatch, explicit_output
from ustaad.config import locations
from ustaad.core import Effect, Mode
from ustaad.core.contracts import CommandResult, ExecutionContext, Grants, Outcome
from ustaad.core.policy import Plan, authorize
from ustaad.core.registry import CommandDescriptor, Registry


def test_composition(tmp_path: Path):
    assert "text.normalize" in compose().entries and compose() is not compose()
    (tmp_path / ".ustaad.toml").write_text("bad[")
    for flag in ("--help", "--version"):
        r = subprocess.run(
            [sys.executable, "-B", "-m", "ustaad", flag],
            cwd=tmp_path,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            check=True,
        )
        assert r.stdout and not r.stderr and b"\x1b" not in r.stdout
        assert b"normalize" not in r.stdout


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    for var in (
        "HOME",
        "USERPROFILE",
        "WIN_PD_OVERRIDE_LOCAL_APPDATA",
        "XDG_CONFIG_HOME",
        "XDG_STATE_HOME",
    ):
        monkeypatch.setenv(var, str(tmp_path / "profile"))
    user, state = locations()
    assert user.is_relative_to(tmp_path) and state.is_relative_to(tmp_path)
    assert not user.parent.exists() and not state.exists()
    (tmp_path / ".ustaad.toml").write_text("bad[")
    root = tmp_path / "project"
    root.mkdir()
    (root / "pyproject.toml").touch()
    return root


def test_layers(project: Path):
    user, _ = locations()
    user.parent.mkdir(parents=True)
    user.write_text(
        'output.quiet=true\noutput.color="never"\ntraversal.exclude=["old"]'
    )
    (project / ".ustaad.toml").write_text('limits.files=17\noutput.format="json"')
    sub = project / "sub"
    sub.mkdir()
    explicit = project / "options"
    explicit.write_text('traversal.exclude=["cache"]')
    contexts: list[ExecutionContext] = []

    def handler(data: object, ctx: ExecutionContext) -> CommandResult:
        contexts.append(ctx)
        return CommandResult(ctx.command_id)

    reg = Registry(
        [CommandDescriptor("test", "check", "test", str, handler, formats=("json",))]
    )
    app = typer.Typer()

    @app.callback(invoke_without_command=True)
    def run(ctx: typer.Context, quiet: bool = False) -> None:
        out, err = BytesIO(), BytesIO()
        code = dispatch(
            reg,
            "test.check",
            None,
            cwd=sub,
            root=project,
            output=out,
            diagnostic=err,
            explicit=explicit,
            options=explicit_output(ctx),
        )
        assert code == 0 and not err.getvalue()
        assert json.loads(out.getvalue())["status"] == "success"

    runner = CliRunner()
    for args in ([], ["--no-quiet"]):
        r = runner.invoke(app, args, catch_exceptions=False)
        assert r.exit_code == 0, r.output
    a, b = contexts
    assert a.quiet and not b.quiet
    assert a.budget.limits.files == 17 and not b.color
    assert dict(b.config)["traversal.exclude"] == (project / "cache",)
    assert [x[0] for x in dict(b.origins)["output.quiet"]] == ["default", "user", "cli"]
    assert explicit in b.protected and user in a.protected


@pytest.mark.parametrize(
    "problem,expected",
    [
        ("apply=true", 4),
        ("output.allow-mutation=true", 4),
        ("safety=false", 4),
        ("limits.files=0", 2),
        ("missing", 3),
        ("invalid[", 2),
        ("output.format='raw'", 2),
        ("interrupt", 130),
        ("external", 5),
        ("overflow", 4),
        ("denied", 4),
        ("unsupported", 2),
        ("protected", 4),
        ("fallback", 5),
        ("encoding-interrupt", 130),
        ("human", 0),
    ],
)
def test_boundary(
    project: Path, problem: str, expected: int, monkeypatch: pytest.MonkeyPatch
):
    target = project / "settings"

    def handler(data: object, ctx: ExecutionContext) -> CommandResult:
        if problem == "interrupt":
            raise KeyboardInterrupt
        if problem == "external":
            raise RuntimeError("SYNTHETIC")
        if problem == "protected":
            authorize(ctx, Plan(Effect.REPLACE, target, True))
        return CommandResult(ctx.command_id)

    grants = Grants(frozenset({Effect.REPLACE}), frozenset({target}))
    reg = Registry(
        [
            CommandDescriptor(
                "test",
                "check",
                "test",
                str,
                handler,
                Grants() if problem == "denied" else grants,
                ("human",) if problem == "unsupported" else ("human", "json"),
            )
        ]
    )
    if problem != "missing":
        target.write_text(
            problem
            if "=" in problem or "[" in problem
            else ("limits.output_bytes=1" if problem == "overflow" else "")
        )
    if problem in {"fallback", "encoding-interrupt"}:

        def fail(*args: object) -> str:
            if problem == "encoding-interrupt":
                raise KeyboardInterrupt
            from ustaad.core.protection import Unavailable

            return Unavailable("diagnostic-unavailable")

        monkeypatch.setattr("ustaad.core.reporting.redact", fail)
    out, err = BytesIO(), BytesIO()
    code = dispatch(
        reg,
        "test.check",
        None,
        root=project,
        cwd=project,
        grants=grants,
        mode=Mode.EXECUTE,
        explicit=target,
        output=out,
        diagnostic=err,
        options={"quiet": True, "format": "human" if problem == "human" else "json"},
    )
    assert code == expected
    assert bool(err.getvalue()) == bool(expected)
    assert b"SYNTHETIC" not in out.getvalue() + err.getvalue()
    if out.getvalue() and expected:
        assert json.loads(out.getvalue())["exit_code"] == expected
    assert not locations()[0].parent.exists()


def test_sink_after_commit(project: Path):
    def handler(data: object, ctx: ExecutionContext) -> CommandResult:
        return CommandResult(
            ctx.command_id, (Outcome(1, "a", "committed", ("created",)),)
        )

    reg = Registry([CommandDescriptor("test", "check", "test", str, handler)])
    with (project / "pyproject.toml").open("rb") as stream:
        assert (
            dispatch(
                reg,
                "test.check",
                None,
                root=project,
                cwd=project,
                output=stream,
                diagnostic=BytesIO(),
            )
            == 6
        )


def test_real_preview_fixture(project: Path, monkeypatch: pytest.MonkeyPatch):
    import hashlib
    import os

    git = project / ".git"
    (git / "objects").mkdir(parents=True)
    (git / "refs").mkdir()
    (git / "HEAD").write_text("ref: refs/heads/fixture\n")
    header = b"DIRC" + (2).to_bytes(4, "big") + bytes(4)
    (git / "index").write_bytes(
        header + hashlib.sha1(header, usedforsecurity=False).digest()
    )
    check = subprocess.run(
        ["git", "--no-optional-locks", "rev-parse", "--is-inside-work-tree"],
        cwd=project,
        env={
            **os.environ,
            "HOME": str(project),
            "USERPROFILE": str(project),
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_NOSYSTEM": "1",
        },
        capture_output=True,
    )
    assert check.stdout.strip() == b"true", check.stderr

    def snapshot() -> dict[Path, bytes]:
        return {
            p: hashlib.sha256(p.read_bytes()).digest()
            for p in project.rglob("*")
            if p.is_file()
        }

    initial = snapshot()
    target = project / "input"
    grants = Grants(frozenset({Effect.REPLACE}), frozenset({target}))

    def handler(data: object, ctx: ExecutionContext) -> CommandResult:
        assert (
            authorize(ctx, Plan(Effect.REPLACE, target, confirmed=True, backup=True))
            is None
        )
        return CommandResult(ctx.command_id)

    def unexpected(*args: object, **kwargs: object) -> None:
        raise AssertionError("unexpected process")

    reg = Registry(
        [CommandDescriptor("test", "check", "test", str, handler, capabilities=grants)]
    )
    monkeypatch.setattr(subprocess, "Popen", unexpected)
    monkeypatch.setattr(os, "system", unexpected)
    assert (
        dispatch(
            reg,
            "test.check",
            None,
            cwd=project,
            root=project,
            output=BytesIO(),
            diagnostic=BytesIO(),
            mode=Mode.PREVIEW,
            grants=grants,
        )
        == 0
    )
    assert snapshot() == initial


@pytest.mark.parametrize("newline", [b"\n", b"\r\n"])
def test_raw_pipe(tmp_path: Path, newline: bytes):
    import os

    raw = "  नमस्ते ✨".encode() + newline
    script = """from ustaad.core.reporting import deliver
import sys
assert sys.stdin.buffer.read()==b''
raise SystemExit(deliver(bytes.fromhex(sys.argv[1]),sys.stdout.buffer,raw=True))
"""
    r = subprocess.run(
        [sys.executable, "-B", "-c", script, raw.hex()],
        cwd=tmp_path,
        capture_output=True,
        env=dict(os.environ, NO_COLOR="1"),
        stdin=subprocess.DEVNULL,
        check=True,
    )
    assert r.stdout == raw and not r.stderr
