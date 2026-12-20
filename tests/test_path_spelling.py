"""Grant spelling regressions on real temporary filesystem objects."""

import json
import os
from dataclasses import replace
from pathlib import Path

import pytest
from typer.testing import CliRunner

from ustaad import cli
from ustaad.core import Effect, Mode
from ustaad.core.contracts import ExecutionContext, Grants
from ustaad.core.limits import Refused
from ustaad.core.paths import inspect_path
from ustaad.core.policy import Plan, check_effect
from ustaad.core.traversal import (
    inspect_target_entry,
    read_traversed_file_bounded,
    traverse_read_only,
)
from ustaad.utilities.text._common import read_input_safe


def context(root: Path, grant: Path) -> ExecutionContext:
    return ExecutionContext(
        "csv.inspect",
        root,
        root,
        Mode.INSPECT,
        Grants(frozenset({Effect.READ}), frozenset({grant}), True),
    )


@pytest.fixture
def spellings(tmp_path: Path) -> tuple[Path, Path]:
    actual = tmp_path.resolve() / "Mixed Space" / "Nested"
    actual.mkdir(parents=True)
    other = tmp_path.resolve() / "mIXED sPACE" / "nESTED"
    if os.name != "nt" or not other.exists() or not other.samefile(actual):
        pytest.skip("requires equivalent Windows directory spellings")
    (actual / "Café.csv").write_bytes(b"a,b\n1,2\n")
    return actual, other


@pytest.mark.parametrize("variant", ["drive", "parent", "leaf"])
def test_existing_read(spellings: tuple[Path, Path], variant: str) -> None:
    actual, other = spellings
    source = actual / "Café.csv"
    target = {
        "drive": Path(str(source.drive.swapcase()) + str(source)[2:]),
        "parent": other / source.name,
        "leaf": actual / "cAFé.CSV",
    }[variant]
    assert source.samefile(target)
    ctx = context(actual, source)
    facts = inspect_path(actual, target, ctx.budget)
    assert read_input_safe(facts, ctx) == b"a,b\n1,2\n"
    check_effect(ctx, Plan(Effect.READ, target))
    assert inspect_target_entry(str(target), ctx).path.samefile(source)


def test_directory_grant(spellings: tuple[Path, Path]) -> None:
    actual, other = spellings
    ctx = context(actual, actual)
    check_effect(ctx, Plan(Effect.READ, other, recursive=True))
    assert traverse_read_only(str(other), ctx).entries
    with pytest.raises(Refused):
        check_effect(
            replace(ctx, grants=replace(ctx.grants, recursive=False)),
            Plan(Effect.READ, other, recursive=True),
        )


def test_create_exact_leaf(spellings: tuple[Path, Path]) -> None:
    actual, other = spellings
    ctx = replace(
        context(actual, actual),
        mode=Mode.EXECUTE,
        grants=Grants(frozenset({Effect.CREATE}), frozenset({actual / "New.csv"})),
    )
    check_effect(ctx, Plan(Effect.CREATE, other / "New.csv"))
    for name in ("new.csv", "Other.csv"):
        with pytest.raises(Refused):
            check_effect(ctx, Plan(Effect.CREATE, other / name))
    with pytest.raises(Refused):
        check_effect(ctx, Plan(Effect.READ, other / "New.csv"))


@pytest.mark.parametrize("command", ["csv", "snapshot", "workflow", "api", "output"])
def test_mixed_cwd(
    spellings: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    actual, other = spellings
    monkeypatch.chdir(other)
    monkeypatch.setattr(
        cli, "locations", lambda: (actual / "config.toml", actual / "state")
    )
    (actual / "Data.json").write_bytes(b'{"a":1}')
    args = {
        "csv": ["csv", "inspect", "Café.csv"],
        "snapshot": ["snapshot", "create", ".", "-o", "snap.json", "--preview"],
        "workflow": ["workflow", "run", "codebase-overview"],
        "api": ["api", "validate", "Data.json", "--schema", '{"type":"object"}'],
        "output": ["csv", "filter", str(actual / "Café.csv"), "-o", "New.csv"],
    }[command]
    runner = CliRunner()
    result = runner.invoke(cli.app, [*args, "--format", "json"])
    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert payload["status"] == ("preview" if command == "snapshot" else "success")
    assert not (actual / "snap.json").exists()
    assert (actual / "Café.csv").read_bytes() == b"a,b\n1,2\n"
    if command == "output":
        dest = actual / "New.csv"
        assert dest.read_bytes() == b"a,b\n1,2\n"
        dest.write_bytes(b"keep")
        assert runner.invoke(cli.app, args).exit_code != 0
        assert dest.read_bytes() == b"keep"


def test_no_scope_expansion(tmp_path: Path) -> None:
    root = tmp_path / "Work"
    root.mkdir()
    source = root / "input"
    source.touch()
    ctx = context(root, source)
    for name in ("Work2", "Sibling"):
        sibling = tmp_path / name
        sibling.mkdir()
        peer = sibling / "input"
        peer.touch()
        with pytest.raises(Refused):
            check_effect(ctx, Plan(Effect.READ, peer))
    for target in (root / ".." / "Work" / "input", root / ".git" / "index"):
        with pytest.raises(Refused):
            inspect_path(root, target, ctx.budget)
    with pytest.raises(Refused):
        check_effect(ctx, Plan(Effect.CREATE, source))


def test_distinct_case_objects(tmp_path: Path) -> None:
    first = tmp_path / "Input"
    second = tmp_path / "input"
    first.touch()
    if second.exists():
        pytest.skip("requires a case-sensitive directory")
    second.touch(exist_ok=False)
    assert not first.samefile(second)
    with pytest.raises(Refused):
        check_effect(context(tmp_path, first), Plan(Effect.READ, second))


def test_recursive_access(spellings: tuple[Path, Path]) -> None:
    actual, other = spellings
    ctx = context(actual.parent, actual.parent)
    path = other / "Café.csv"
    entry = inspect_target_entry(str(path), context(actual, path))
    assert read_traversed_file_bounded(entry, ctx, max_file_bytes=32) == b"a,b\n1,2\n"
    with pytest.raises(Refused):
        read_traversed_file_bounded(
            entry,
            replace(ctx, grants=replace(ctx.grants, recursive=False)),
            max_file_bytes=32,
        )


def test_unverifiable_grant(spellings: tuple[Path, Path]) -> None:
    actual, other = spellings
    ctx = context(actual, actual / "Missing")
    with pytest.raises(Refused):
        check_effect(ctx, Plan(Effect.READ, other / "Missing"))
    source = actual / "Café.csv"
    ctx = replace(
        context(actual, source),
        mode=Mode.EXECUTE,
        grants=Grants(frozenset({Effect.REPLACE}), frozenset({source})),
    )
    with pytest.raises(Refused):
        check_effect(ctx, Plan(Effect.REPLACE, other / source.name, confirmed=True))


def test_linked_grant(spellings: tuple[Path, Path]) -> None:
    actual, other = spellings
    alias = actual / "alias"
    try:
        alias.symlink_to(actual, target_is_directory=True)
    except OSError as exc:
        pytest.skip(f"directory symlinks unavailable: {exc.errno}")
    ctx = context(actual, alias / "Café.csv")
    with pytest.raises(Refused):
        check_effect(ctx, Plan(Effect.READ, other / "alias" / "Café.csv"))
