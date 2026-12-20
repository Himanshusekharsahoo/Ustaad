from __future__ import annotations

# The fixture document intentionally uses a dynamic JSON-shaped schema.
# pyright: reportGeneralTypeIssues=false, reportIndexIssue=false, reportArgumentType=false, reportOperatorIssue=false
import json
from dataclasses import replace
from pathlib import Path

from typer.testing import CliRunner

from ustaad.cli import app, compose
from ustaad.core import Effect, Mode
from ustaad.core.contracts import ExecutionContext, Grants
from ustaad.core.limits import Budget
from ustaad.utilities.snapshot import (
    parse_snapshot,
    run_compare,
    run_create,
    run_inspect,
)


def _ctx(
    root: Path, target: Path | None = None, *, mode: Mode = Mode.INSPECT
) -> ExecutionContext:
    targets = {root}
    if target is not None:
        targets.add(target)
    return ExecutionContext(
        "snapshot.test",
        root,
        root,
        mode,
        Grants(frozenset({Effect.READ, Effect.CREATE}), frozenset(targets), True),
        Budget(),
    )


def test_snapshot_create_and_inspect_are_structured_and_bounded(tmp_path: Path):
    (tmp_path / "folder").mkdir()
    (tmp_path / "folder" / "a.txt").write_text("a", encoding="utf-8")
    output = tmp_path / "snapshot.json"
    result = run_create(
        _ctx(tmp_path, output, mode=Mode.EXECUTE),
        ".",
        output=str(output),
        checksum=True,
    )
    assert not result.errors
    inspected = run_inspect(_ctx(tmp_path, output), str(output))
    data = dict(inspected.data)
    assert data["schema"] == "ustaad.snapshot"
    assert data["valid"] is True


def test_snapshot_parser_rejects_duplicate_paths_and_unsafe_paths(tmp_path: Path):
    duplicate = tmp_path / "duplicate.json"
    duplicate.write_text(
        '{"schema":"ustaad.snapshot","version":1,"created_at":"x","scope":{"root":"."},"complete":true,"entries":[{"path":"a","type":"file","size_bytes":0,"mtime_ns":0},{"path":"a","type":"file","size_bytes":0,"mtime_ns":0}]}',
        encoding="utf-8",
    )
    try:
        parse_snapshot(_ctx(tmp_path, duplicate), str(duplicate))
    except ValueError:
        pass
    else:
        raise AssertionError("duplicate snapshot paths must be rejected")

    unsafe = json.loads(duplicate.read_text(encoding="utf-8"))
    unsafe["entries"] = [
        {"path": "../secret", "type": "file", "size_bytes": 0, "mtime_ns": 0}
    ]
    duplicate.write_text(json.dumps(unsafe), encoding="utf-8")
    try:
        parse_snapshot(_ctx(tmp_path, duplicate), str(duplicate))
    except ValueError:
        pass
    else:
        raise AssertionError("unsafe snapshot paths must be rejected")


def test_snapshot_compare_does_not_read_original_files(tmp_path: Path):
    left = tmp_path / "left.json"
    right = tmp_path / "right.json"
    doc = {
        "schema": "ustaad.snapshot",
        "version": 1,
        "created_at": "x",
        "scope": {"root": "."},
        "complete": True,
        "entries": [
            {
                "path": "a.txt",
                "type": "file",
                "size_bytes": 1,
                "mtime_ns": 1,
                "checksum": {"algorithm": "sha256", "digest": "a" * 64},
            }
        ],
    }
    left.write_text(json.dumps(doc), encoding="utf-8")
    changed = dict(doc)
    changed["entries"] = [{**doc["entries"][0], "size_bytes": 2}]
    right.write_text(json.dumps(changed), encoding="utf-8")
    context = _ctx(tmp_path, left)
    context = replace(
        context,
        grants=Grants(
            frozenset({Effect.READ, Effect.CREATE}),
            frozenset({tmp_path, left, right}),
            True,
        ),
    )
    result = run_compare(context, str(left), str(right), checksums=False)
    assert "a.txt" in dict(result.data)["modified"]


def test_snapshot_registry_and_cli_help():
    registry = compose()
    assert len(registry.entries) == 115
    assert {key for key in registry.entries if key.startswith("snapshot.")} == {
        "snapshot.create",
        "snapshot.tree",
        "snapshot.export",
        "snapshot.compare",
        "snapshot.inspect",
    }
    result = CliRunner().invoke(app, ["snapshot", "create", "--help"])
    assert result.exit_code == 0
    assert "--output" in result.stdout
    assert "--checksum" in result.stdout
