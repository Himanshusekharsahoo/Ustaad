from __future__ import annotations

# CommandResult data is deliberately JSON-shaped and therefore dynamic.
# pyright: reportUnknownVariableType=false, reportUnknownArgumentType=false, reportArgumentType=false, reportUnknownMemberType=false, reportAttributeAccessIssue=false, reportOperatorIssue=false, reportIndexIssue=false
import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from ustaad.cli import app
from ustaad.core import Effect, Mode
from ustaad.core.contracts import ExecutionContext, Grants
from ustaad.core.limits import Budget
from ustaad.core.traversal import TraversalFailure
from ustaad.presentation.project_workflows import PROJECT_WORKFLOW_DISPATCH
from ustaad.utilities.project import (
    run_audit,
    run_dependencies,
    run_detect,
    run_health,
    run_structure,
)


def _context(root: Path, command: str) -> ExecutionContext:
    return ExecutionContext(
        command,
        root,
        root,
        Mode.INSPECT,
        Grants(frozenset({Effect.READ}), frozenset({root}), True),
        Budget(),
    )


def _fixture(root: Path) -> None:
    (root / "src").mkdir()
    (root / "tests").mkdir()
    (root / "docs").mkdir()
    (root / ".github" / "workflows").mkdir(parents=True)
    (root / "src" / "main.py").write_text("print('ok')\n", encoding="utf-8")
    (root / "tests" / "test_main.py").write_text(
        "def test_ok(): pass\n", encoding="utf-8"
    )
    (root / "docs" / "guide.md").write_text("Guide\n", encoding="utf-8")
    (root / "README.md").write_text("Project\n", encoding="utf-8")
    (root / "LICENSE").write_text("MIT\n", encoding="utf-8")
    (root / ".github" / "workflows" / "ci.yml").write_text(
        "name: ci\n", encoding="utf-8"
    )
    (root / "pyproject.toml").write_text(
        "[project]\nname='demo'\ndependencies=['rich>=13']\n",
        encoding="utf-8",
    )
    (root / "package.json").write_text(
        json.dumps({"dependencies": {"react": "^18"}}), encoding="utf-8"
    )
    (root / "package-lock.json").write_text("{}", encoding="utf-8")


def test_detect_uses_shared_inventory_and_reports_static_evidence(tmp_path: Path):
    _fixture(tmp_path)
    data = dict(run_detect(_context(tmp_path, "project.detect"), str(tmp_path)).data)
    assert data["languages"] == ["Python"]
    assert "Node.js project" in data["frameworks"]
    assert "npm" in data["package_managers"]
    assert data["complete"] is True


def test_structure_health_and_dependencies_are_structured(tmp_path: Path):
    _fixture(tmp_path)
    structure = dict(
        run_structure(_context(tmp_path, "project.structure"), str(tmp_path)).data
    )
    dependencies = dict(
        run_dependencies(_context(tmp_path, "project.dependencies"), str(tmp_path)).data
    )
    health = dict(
        run_health(
            _context(tmp_path, "project.health"), str(tmp_path), include_hidden=True
        ).data
    )
    assert structure["categories"]["source"] == 2
    assert structure["categories"]["tests"] >= 1
    assert set(dependencies["manifests"]) == {"pyproject.toml", "package.json"}
    assert dependencies["manifest_details"]["pyproject.toml"]["dependencies"] == [
        "rich>=13"
    ]
    assert all(health["checks"].values())


def test_audit_consolidates_without_advertising_execution(tmp_path: Path):
    _fixture(tmp_path)
    data = dict(run_audit(_context(tmp_path, "project.audit"), str(tmp_path)).data)
    assert set(data) == {
        "root",
        "complete",
        "detect",
        "structure",
        "dependencies",
        "health",
        "recommendations",
    }
    assert data["complete"] is True


def test_malformed_manifest_is_reported_without_execution(tmp_path: Path):
    (tmp_path / "package.json").write_text("{bad", encoding="utf-8")
    data = dict(
        run_dependencies(_context(tmp_path, "project.dependencies"), str(tmp_path)).data
    )
    assert data["manifest_errors"]


def test_filters_and_limit_are_forwarded_to_shared_inventory(tmp_path: Path):
    _fixture(tmp_path)
    (tmp_path / "extra.txt").write_text("x", encoding="utf-8")
    data = dict(
        run_detect(
            _context(tmp_path, "project.detect"),
            str(tmp_path),
            limit=1,
        ).data
    )
    assert data["files"] == 1
    assert data["complete"] is False


def test_project_cli_help_and_json_smoke():
    result = CliRunner().invoke(app, ["project", "detect", "--help"])
    assert result.exit_code == 0
    assert "--include" in result.stdout
    assert "--limit" in result.stdout


def test_project_workflows_are_registered():
    assert set(PROJECT_WORKFLOW_DISPATCH) == {
        "project.detect",
        "project.structure",
        "project.dependencies",
        "project.health",
        "project.audit",
    }


def test_project_discovery_fails_closed_without_read_grant(tmp_path: Path):
    context = ExecutionContext(
        "project.detect", tmp_path, tmp_path, Mode.INSPECT, Grants(), Budget()
    )
    with pytest.raises(TraversalFailure):
        run_detect(context, str(tmp_path))


def test_project_workflow_dispatches_authorized_recursive_read(tmp_path: Path):
    calls: list[tuple[object, ...]] = []

    class Host:
        cwd = tmp_path

        def prompt_fields(self, *_args: object, **_kwargs: object):
            return (".",), None

        def execute(self, *args: object) -> None:
            calls.append(args)
            return None

        def show_result(self, *_args: object) -> tuple[None, int]:
            return None, 0

    PROJECT_WORKFLOW_DISPATCH["project.detect"](Host())
    assert calls and calls[0][0] == "project.detect"
    assert calls[0][3].recursive is True
