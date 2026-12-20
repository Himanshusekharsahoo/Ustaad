"""Scaffolding template, safety, creation, and integration tests."""

from __future__ import annotations

# The scaffold engine returns bounded JSON-shaped records.
# pyright: reportUnknownArgumentType=false, reportUnknownVariableType=false, reportGeneralTypeIssues=false, reportUnknownMemberType=false, reportUnknownParameterType=false, reportIndexIssue=false, reportMissingParameterType=false
from pathlib import Path

from typer.testing import CliRunner

from ustaad.cli import app, compose
from ustaad.core import Effect, Mode
from ustaad.core.contracts import ExecutionContext, Grants
from ustaad.core.limits import Budget
from ustaad.presentation.scaffold_workflows import SCAFFOLD_WORKFLOW_DISPATCH
from ustaad.utilities import scaffold


def _ctx(
    root: Path,
    *targets: Path,
    mode: Mode = Mode.INSPECT,
    effects: frozenset[Effect] = frozenset({Effect.READ}),
) -> ExecutionContext:
    return ExecutionContext(
        "scaffold.test",
        root,
        root,
        mode,
        Grants(effects, frozenset({root, *targets}), True),
        Budget(),
    )


def _data(result) -> dict[str, object]:
    return dict(result.data)


def test_bundled_templates_list_and_inspect() -> None:
    context = _ctx(Path.cwd())
    listed = scaffold.run_list(context)
    records = _data(listed)["templates"]
    assert _data(listed)["count"] == 5
    assert {item["id"] for item in records} == {
        "python-app",
        "fastapi-backend",
        "node-app",
        "express-backend",
        "python-cli",
    }
    inspected = scaffold.run_inspect(context, "python-app")
    metadata = _data(inspected)["template"]
    assert "README.md" in metadata["expected_files"]
    assert metadata["provenance"].startswith("Original")


def test_preview_is_deterministic_and_does_not_write(tmp_path: Path) -> None:
    destination = tmp_path / "generated"
    context = _ctx(
        tmp_path,
        destination,
        mode=Mode.PREVIEW,
        effects=frozenset({Effect.READ, Effect.CREATE}),
    )
    first = scaffold.run_preview(
        context,
        "python-app",
        destination=str(destination),
        variables=("project_name=demo-app",),
    )
    second = scaffold.run_preview(
        context,
        "python-app",
        destination=str(destination),
        variables=("project_name=demo-app",),
    )
    assert _data(first) == _data(second)
    assert _data(first)["validation"]["valid"] is True
    assert not destination.exists()


def test_create_validate_and_collision_are_safe(tmp_path: Path) -> None:
    destination = tmp_path / "demo"
    context = _ctx(
        tmp_path,
        destination,
        mode=Mode.EXECUTE,
        effects=frozenset({Effect.READ, Effect.CREATE}),
    )
    refused = scaffold.run_create(
        context,
        "python-app",
        destination=str(destination),
        variables=("project_name=demo",),
        confirm=False,
    )
    assert refused.errors[0].kind == "confirmation-required"
    created = scaffold.run_create(
        context,
        "python-app",
        destination=str(destination),
        variables=("project_name=demo",),
        confirm=True,
    )
    assert created.errors == ()
    assert (destination / "src" / "demo" / "main.py").is_file()
    validated = scaffold.run_validate(
        _ctx(tmp_path, destination),
        str(destination),
        template="python-app",
        variables=("project_name=demo",),
    )
    assert _data(validated)["valid"] is True
    collision = scaffold.run_preview(
        _ctx(
            tmp_path,
            destination,
            mode=Mode.PREVIEW,
            effects=frozenset({Effect.READ, Effect.CREATE}),
        ),
        "python-app",
        destination=str(destination),
        variables=("project_name=demo",),
    )
    conflicts = _data(collision)["conflicts"]
    assert isinstance(conflicts, list)
    assert "destination-exists" in conflicts
    assert _data(collision)["validation"]["valid"] is False


def test_unsafe_variables_paths_and_failure_cleanup(
    tmp_path: Path, monkeypatch
) -> None:
    destination = tmp_path / "unsafe"
    preview_context = _ctx(
        tmp_path,
        destination,
        mode=Mode.PREVIEW,
        effects=frozenset({Effect.READ, Effect.CREATE}),
    )
    unsafe = scaffold.run_preview(
        preview_context,
        "python-app",
        destination=str(tmp_path / ".." / "outside"),
        variables=("project_name=bad",),
    )
    assert unsafe.errors[0].kind == "unsafe-destination"
    unknown = scaffold.run_preview(
        preview_context,
        "python-app",
        destination=str(destination),
        variables=("project_name=bad", "unknown=value"),
    )
    assert unknown.errors[0].kind == "unknown-variable"

    def fail_fsync(_fd: int) -> None:
        raise OSError("synthetic write failure")

    monkeypatch.setattr(scaffold.os, "fsync", fail_fsync)
    failed = scaffold.run_create(
        _ctx(
            tmp_path,
            destination,
            mode=Mode.EXECUTE,
            effects=frozenset({Effect.READ, Effect.CREATE}),
        ),
        "python-app",
        destination=str(destination),
        variables=("project_name=bad",),
        confirm=True,
    )
    assert failed.errors
    assert not destination.exists()


def test_template_validation_and_registry_cli_integration(tmp_path: Path) -> None:
    context = _ctx(Path.cwd())
    for template_id in (
        "python-app",
        "fastapi-backend",
        "node-app",
        "express-backend",
        "python-cli",
    ):
        result = scaffold.run_validate(context, template_id)
        assert _data(result)["valid"] is True
    registry = compose()
    assert len(registry.entries) == 115
    assert {key for key in registry.entries if key.startswith("scaffold.")} == {
        "scaffold.list",
        "scaffold.inspect",
        "scaffold.preview",
        "scaffold.create",
        "scaffold.validate",
    }
    assert set(SCAFFOLD_WORKFLOW_DISPATCH) == {
        "scaffold.list",
        "scaffold.inspect",
        "scaffold.preview",
        "scaffold.create",
        "scaffold.validate",
    }
    result = CliRunner().invoke(app, ["scaffold", "list", "--format", "json"])
    assert result.exit_code == 0
    assert '"count":5' in result.stdout.replace(" ", "")
