from dataclasses import replace
from pathlib import Path

import pytest

from ustaad.core import Effect, Mode
from ustaad.core.contracts import ExecutionContext, Grants
from ustaad.core.limits import Refused
from ustaad.core.policy import Plan, authorize


def test_preview(tmp_path: Path):
    p = tmp_path / "a"
    plan = Plan(Effect.REPLACE, p, backup=True)
    ctx = ExecutionContext(
        "a", tmp_path, tmp_path, Mode.PREVIEW, Grants(frozenset(Effect), frozenset({p}))
    )
    for effect in (Effect.CREATE, Effect.READ):
        with pytest.raises(ValueError):
            authorize(ctx, replace(plan, effect=effect))
    with pytest.raises(ValueError):
        authorize(ctx, Plan(Effect.CREATE, p))
    assert authorize(ctx, plan) is None
    assert not list(tmp_path.iterdir())
    live = replace(ctx, mode=Mode.EXECUTE)
    for bad in (
        plan,
        replace(plan, confirmed=True, recursive=True),
        replace(plan, target=tmp_path),
        Plan(Effect.NETWORK, p),
    ):
        with pytest.raises(Refused):
            authorize(live, bad)
    yes = replace(plan, confirmed=True)
    with pytest.raises(Refused):
        authorize(replace(live, grants=Grants()), yes)
    with pytest.raises(Refused):
        authorize(replace(live, mode=Mode.INSPECT), yes)
    assert authorize(live, Plan(Effect.READ, p)) is None
    permit = authorize(live, yes)
    assert permit
    permit.consume(Effect.REPLACE)
    with pytest.raises(Refused):
        permit.consume(Effect.REPLACE)


def test_preview_control(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    import os
    import socket
    import subprocess
    import sys

    target = tmp_path / "data"
    target.write_bytes(b"unchanged")
    git = tmp_path / ".git"
    git.mkdir()
    index = git / "index"
    index.write_bytes(b"sentinel")
    events: list[str] = []

    def deny(*args: object, **kwargs: object) -> None:
        events.append("blocked")
        raise RuntimeError("blocked")

    ctx = ExecutionContext(
        "test",
        tmp_path,
        tmp_path,
        Mode.PREVIEW,
        Grants(frozenset(Effect), frozenset({target})),
    )
    with monkeypatch.context() as m:
        m.setattr(Path, "write_bytes", deny)
        m.setattr(os, "open", deny)
        m.setattr(socket, "getaddrinfo", deny)
        m.setattr(subprocess, "Popen", deny)
        assert authorize(ctx, Plan(Effect.REPLACE, target, backup=True)) is None
        assert not events
        with pytest.raises(RuntimeError):
            target.write_bytes(b"control")
        with pytest.raises(RuntimeError):
            socket.getaddrinfo("localhost", 1)
        with pytest.raises(RuntimeError):
            subprocess.Popen([sys.executable, "-V"])
    assert len(events) == 3 and target.read_bytes() == b"unchanged"
    assert index.read_bytes() == b"sentinel"


def test_combined_flags(tmp_path: Path):
    path = tmp_path / "item"
    ctx = ExecutionContext(
        "test",
        tmp_path,
        tmp_path,
        Mode.EXECUTE,
        Grants(frozenset(Effect), frozenset({path}), True),
    )
    plan = Plan(Effect.REPLACE, path, confirmed=True, recursive=True)
    with pytest.raises(Refused):
        authorize(ctx, plan)
    assert authorize(ctx, replace(plan, recursive_write=True))
    preview = replace(ctx, mode=Mode.PREVIEW)
    for effect in (Effect.CREATE, Effect.NETWORK):
        with pytest.raises(ValueError):
            authorize(preview, Plan(effect, path))
    with pytest.raises(Refused):
        authorize(ctx, Plan(Effect.REPLACE, path.with_name("ITEM"), confirmed=True))
