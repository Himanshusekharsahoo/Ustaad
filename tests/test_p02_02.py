from dataclasses import replace
from pathlib import Path

import pytest

from ustaad.core.contracts import CommandResult, ExecutionContext
from ustaad.core.registry import CommandDescriptor, Registry, resolve


def test_catalog(tmp_path: Path):
    calls: list[str] = []

    def handle(data: object, ctx: ExecutionContext) -> CommandResult:
        calls.append(str(data))
        return CommandResult(ctx.command_id)

    a = CommandDescriptor("fixture", "a", "A", str, handle)
    b = replace(a, name="b")
    for seq in ([a, b], [b, a]):
        assert list(Registry(seq).entries) == ["fixture.a", "fixture.b"]
    cmd = resolve(Registry([b, a]), a.id)
    cmd.handler(cmd.validate(1), ExecutionContext(a.id, tmp_path, tmp_path))
    assert calls == ["1"]
    with pytest.raises(ValueError):
        Registry([a, a])
    with pytest.raises(ValueError):
        resolve(Registry(), "missing")
    with pytest.raises(ValueError):
        replace(a, name="A")
    with pytest.raises(ValueError):
        replace(a, formats=("raw",))


def test_grant_ceiling(tmp_path: Path):
    from ustaad.core import Effect
    from ustaad.core.contracts import Grants

    def handler(data: object, ctx: ExecutionContext) -> CommandResult:
        return CommandResult(ctx.command_id)

    cmd = CommandDescriptor("test", "check", "test", str, handler)
    ctx = ExecutionContext(cmd.id, tmp_path, tmp_path)
    assert cmd.invoke(ctx, "input").command_id == cmd.id
    with pytest.raises(PermissionError):
        cmd.invoke(replace(ctx, grants=Grants(frozenset({Effect.NETWORK}))), "x")
