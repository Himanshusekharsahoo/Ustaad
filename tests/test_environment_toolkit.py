import json
import os
from dataclasses import replace
from pathlib import Path

import pytest
from typer.testing import CliRunner

from ustaad import cli
from ustaad.core import Effect
from ustaad.core.contracts import ExecutionContext, Grants
from ustaad.core.limits import Budget, Limits, Refused
from ustaad.core.reporting import resolve_exit
from ustaad.core.traversal import TraversalFailure
from ustaad.utilities import environment as env


@pytest.fixture
def root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    base = tmp_path.resolve()
    monkeypatch.chdir(base)
    monkeypatch.setattr(
        cli, "locations", lambda: (base / "config.toml", base / "state")
    )
    (base / ".env").write_bytes(b"A=1\n")
    return base


def context(root: Path, *paths: Path, recursive: bool = False) -> ExecutionContext:
    return ExecutionContext(
        "env.doctor",
        root,
        root,
        grants=Grants(frozenset({Effect.READ}), frozenset(paths), recursive),
    )


@pytest.mark.parametrize("fmt", ["human", "json"])
@pytest.mark.parametrize("name", [".env", "e.env", "nested space/café.env", "absolute"])
def test_doctor_file_only(root: Path, name: str, fmt: str) -> None:
    p = root / name
    p.parent.mkdir(exist_ok=True)
    p.write_bytes(b"A=1\n")
    args = [] if name == ".env" else [str(p) if name == "absolute" else name]
    result = CliRunner().invoke(cli.app, ["env", "doctor", *args, "--format", fmt])
    assert result.exit_code == 0 and not result.stderr
    assert p.read_bytes() == b"A=1\n"
    if fmt == "json":
        payload = json.loads(result.stdout)
        assert payload["status"] == "success" and payload["exit_code"] == 0
        assert payload["data"]["configuration"]["keys"] == ["A"]
        assert payload["limitations"] and payload["skipped"]
        assert payload["data"]["dependencies"] == {}
    else:
        assert "skipped" in result.stdout.lower()


@pytest.mark.parametrize(
    "body,code,kind",
    [
        (b"", 0, ""),
        (b"broken", 1, "malformed-declaration"),
        (b"A=1\nA=2", 1, "duplicate-key"),
        (b"A=$B\nB=$A", 1, "circular-reference"),
        (b"A=", 0, "empty-value"),
        (b"A=TODO", 0, "placeholder"),
        (b"A=$B", 0, "unresolved-reference"),
        (b"\xff", 3, ""),
        (None, 3, ""),
    ],
)
def test_diagnostics(root: Path, body: bytes | None, code: int, kind: str) -> None:
    if body is not None:
        (root / "test.env").write_bytes(body)
    for fmt in ("human", "json"):
        result = CliRunner().invoke(
            cli.app, ["env", "doctor", "test.env", "--format", fmt]
        )
        assert result.exit_code == code
        if fmt == "json":
            payload = json.loads(result.stdout)
            assert payload["exit_code"] == code
            if kind:
                assert kind in [f["kind"] for f in payload["findings"]]


@pytest.mark.parametrize("manifest", [None, "{}", "{"])
def test_project_scope(root: Path, manifest: str | None) -> None:
    if manifest is not None:
        (root / "package.json").write_text(manifest)
    ctx = context(root, root / ".env", root, recursive=True)
    report = env.run_doctor(ctx)
    data = json.loads(json.dumps(dict(report.data)))
    assert data["dependencies"]["manifests"] == (
        [] if manifest is None else ["package.json"]
    )
    assert bool(data["dependencies"]["manifest_errors"]) == (manifest == "{")
    assert resolve_exit(report) == 0
    limited = env.run_doctor(context(root, root / ".env", root))
    assert limited.skipped and not dict(limited.data)["dependencies"]


def test_boundaries(root: Path) -> None:
    source = root / ".env"
    ctx = context(root, source)
    peer = root / "other"
    peer.write_bytes(b"B=2")
    for path in (peer, root / ".git" / "config", root / ".." / "other"):
        with pytest.raises((Refused, TraversalFailure)):
            env.run_check(ctx, str(path))
    with pytest.raises((Refused, TraversalFailure)):
        env.run_dependencies(ctx)
    with pytest.raises((Refused, TraversalFailure)):
        env.run_doctor(replace(ctx, budget=Budget(Limits(input_bytes=1))))


@pytest.mark.parametrize(
    "args",
    [
        ["check"],
        ["doctor"],
        ["compare", "--other", "other"],
        ["missing", "--reference", "other"],
    ],
)
def test_private(root: Path, args: list[str]) -> None:
    (root / ".env").write_bytes(b"export A='PRIVATE_CANARY'\n")
    (root / "other").write_bytes(b"A=other\nB=2")
    for fmt in ("human", "json"):
        r = CliRunner().invoke(cli.app, ["env", *args, "--format", fmt])
        assert r.exit_code == 0 and "PRIVATE_CANARY" not in r.output
        if fmt == "json" and args[0] in {"compare", "missing"}:
            data = json.loads(r.stdout)["data"]
            assert data["changed" if args[0] == "compare" else "missing"] == (
                ["A"] if args[0] == "compare" else ["B"]
            )


def test_mixed_case(root: Path) -> None:
    if os.name != "nt" or not (root / ".ENV").exists():
        pytest.skip("requires equivalent Windows spellings")
    assert resolve_exit(env.run_doctor(context(root, root / ".env"), ".ENV")) == 0


def test_process_opt_in(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ctx = context(root, root / ".env")
    home = str(root / "home")
    monkeypatch.setattr(
        os, "environ", {"ONLY_PROCESS": "synthetic", "USERPROFILE": home, "HOME": home}
    )
    args = ("ONLY_PROCESS",)
    assert dict(env.run_missing(ctx, ".env", args).data)["missing"] == list(args)
    result = env.run_missing(ctx, ".env", args, process_env=True)
    assert dict(result.data)["missing"] == []
    assert "synthetic" not in repr(result)


def test_project_probe_scope(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []

    def probe(name: str) -> None:
        calls.append(name)

    monkeypatch.setattr(env.shutil, "which", probe)
    ctx = context(root, root / ".env", root, recursive=True)
    env.run_doctor(ctx)
    assert not calls
    env.run_dependencies(ctx, probe=tuple(str(i) for i in range(20)))
    assert calls == [str(i) for i in range(16)]
