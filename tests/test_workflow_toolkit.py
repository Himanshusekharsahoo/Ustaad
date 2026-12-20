"""Workflow schema, planning, dispatch, limits, and safety tests."""

from __future__ import annotations

# Workflow records are bounded JSON-shaped data.
# pyright: reportUnknownArgumentType=false, reportUnknownVariableType=false, reportGeneralTypeIssues=false, reportUnknownMemberType=false, reportUnknownParameterType=false, reportIndexIssue=false, reportMissingParameterType=false
import json
from collections.abc import Mapping, Sequence
from pathlib import Path

from typer.testing import CliRunner

from ustaad.cli import app, compose
from ustaad.core import Effect, Mode
from ustaad.core.contracts import ExecutionContext, Grants
from ustaad.core.limits import Budget
from ustaad.presentation.workflow_workflows import WORKFLOW_WORKFLOW_DISPATCH
from ustaad.utilities import workflow


def _ctx(
    root: Path,
    *targets: Path,
    mode: Mode = Mode.INSPECT,
    cancelled: bool = False,
) -> ExecutionContext:
    budget = Budget()
    if cancelled:
        budget.cancel.set()
    return ExecutionContext(
        "workflow.test",
        root,
        root,
        mode,
        Grants(frozenset({Effect.READ}), frozenset({root, *targets}), True),
        budget,
    )


def _data(result) -> dict[str, object]:
    return dict(result.data)


def _definition(
    *, on_failure: str = "stop", steps: Sequence[Mapping[str, object]]
) -> dict[str, object]:
    return {
        "schema": "ustaad.workflow",
        "version": 1,
        "id": "local-check",
        "name": "Local check",
        "description": "Synthetic workflow definition.",
        "provenance": "Synthetic test definition.",
        "variables": [],
        "limits": {"max_steps": 10, "max_duration_ms": 30000},
        "on_failure": on_failure,
        "steps": [dict(step) for step in steps],
    }


def test_bundled_workflows_list_show_validate_and_preview(tmp_path: Path) -> None:
    context = _ctx(tmp_path)
    listed = workflow.run_list(context)
    assert _data(listed)["count"] == 4
    assert {item["id"] for item in _data(listed)["workflows"]} == {
        "project-health",
        "pre-push-safety",
        "environment-dependencies",
        "codebase-overview",
    }
    shown = workflow.run_show(context, "project-health")
    assert _data(shown)["workflow"]["id"] == "project-health"
    valid = workflow.run_validate(context, "codebase-overview")
    assert _data(valid)["valid"] is True
    pre_push = workflow.run_validate(context, "pre-push-safety")
    assert _data(pre_push)["valid"] is True
    pre_push_preview = workflow.run_preview(
        _ctx(tmp_path, tmp_path / ".env"), "pre-push-safety"
    )
    assert any(
        step["command"] == "secrets.staged" for step in _data(pre_push_preview)["steps"]
    )
    preview = workflow.run_preview(context, "codebase-overview")
    assert _data(preview)["network"] is False
    assert _data(preview)["mutates_filesystem"] is False
    assert preview.preview is False
    assert not any(tmp_path.iterdir())


def test_local_definition_is_explicit_and_schema_is_strict(tmp_path: Path) -> None:
    definition = tmp_path / "local.json"
    definition.write_text(
        json.dumps(
            _definition(
                steps=[
                    {"id": "one", "command": "code.stats", "args": {"target": "."}},
                    {"id": "two", "command": "code.languages", "args": {"target": "."}},
                ]
            )
        ),
        encoding="utf-8",
    )
    context = _ctx(tmp_path, definition)
    listed = workflow.run_list(context, definitions=(str(definition),))
    assert _data(listed)["count"] == 5
    definition.write_text(
        json.dumps(
            _definition(
                steps=[
                    {"id": "one", "command": "code.stats", "args": {"target": "."}},
                    {"id": "one", "command": "code.languages", "args": {"target": "."}},
                ]
            )
        ),
        encoding="utf-8",
    )
    invalid = workflow.run_validate(context, str(definition))
    assert invalid.errors[0].kind == "duplicate-step"

    unsupported = tmp_path / "unsupported.json"
    value = _definition(
        steps=[{"id": "one", "command": "workflow.run", "args": {"target": "."}}]
    )
    unsupported.write_text(json.dumps(value), encoding="utf-8")
    invalid = workflow.run_validate(_ctx(tmp_path, unsupported), str(unsupported))
    assert invalid.errors[0].kind == "unsupported-operation"


def test_variable_validation_redaction_and_path_authorization(tmp_path: Path) -> None:
    definition = tmp_path / "variables.json"
    value = _definition(
        steps=[
            {
                "id": "one",
                "command": "code.languages",
                "args": {"target": "{{ target }}", "by": "{{ secret }}"},
            }
        ]
    )
    value["variables"] = [
        {"name": "target", "type": "path", "required": True},
        {"name": "secret", "type": "string", "required": True},
    ]
    definition.write_text(json.dumps(value), encoding="utf-8")
    context = _ctx(tmp_path, definition)
    preview = workflow.run_preview(
        context,
        str(definition),
        variables=("target=.", "secret=synthetic-secret-value"),
    )
    assert "synthetic-secret-value" not in str(preview)
    unauthorized = workflow.run_preview(
        _ctx(tmp_path, definition),
        str(definition),
        variables=("target=child", "secret=safe"),
    )
    assert unauthorized.errors[0].kind == "authorization-expansion"


def test_failure_policies_shared_execution_and_cancellation(tmp_path: Path) -> None:
    steps = [
        {"id": "missing", "command": "code.stats", "args": {"target": "missing"}},
        {"id": "root", "command": "code.stats", "args": {"target": "."}},
    ]
    definition = tmp_path / "continue.json"
    definition.write_text(
        json.dumps(_definition(on_failure="continue", steps=steps)), encoding="utf-8"
    )
    missing = tmp_path / "missing"
    continued = workflow.run_run(_ctx(tmp_path, definition, missing), str(definition))
    data = _data(continued)
    assert data["status"] == "partial"
    assert data["completed"] == 2
    assert data["skipped"] == []

    stopped_definition = tmp_path / "stop.json"
    stopped_definition.write_text(
        json.dumps(_definition(steps=steps)), encoding="utf-8"
    )
    stopped = workflow.run_run(
        _ctx(tmp_path, stopped_definition, missing), str(stopped_definition)
    )
    stopped_data = _data(stopped)
    assert stopped_data["status"] == "failed"
    assert stopped_data["skipped"] == ["root"]

    cancelled = workflow.run_run(
        _ctx(tmp_path, definition, missing, cancelled=True), str(definition)
    )
    assert cancelled.errors[0].kind == "workflow-stopped"


def test_registry_cli_and_interactive_integration() -> None:
    registry = compose()
    assert len(registry.entries) == 115
    assert {key for key in registry.entries if key.startswith("workflow.")} == {
        "workflow.list",
        "workflow.show",
        "workflow.validate",
        "workflow.preview",
        "workflow.run",
    }
    assert set(WORKFLOW_WORKFLOW_DISPATCH) == {
        "workflow.list",
        "workflow.show",
        "workflow.validate",
        "workflow.preview",
        "workflow.run",
    }
    result = CliRunner().invoke(app, ["workflow", "list", "--format", "json"])
    assert result.exit_code == 0
    assert '"count":4' in result.stdout.replace(" ", "")
