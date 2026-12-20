from __future__ import annotations

# Dependency models are intentionally dynamic JSON-shaped records.
# pyright: reportUnknownArgumentType=false, reportUnknownVariableType=false, reportGeneralTypeIssues=false, reportUnknownMemberType=false, reportUnknownParameterType=false, reportMissingParameterType=false, reportIndexIssue=false, reportOperatorIssue=false
import json
from pathlib import Path

from typer.testing import CliRunner

from ustaad.cli import app, compose
from ustaad.core import Effect, Mode
from ustaad.core.contracts import ExecutionContext, Grants
from ustaad.core.limits import Budget
from ustaad.presentation.dependency_workflows import DEPENDENCY_WORKFLOW_DISPATCH
from ustaad.utilities import dependencies


def _ctx(root: Path, *targets: Path) -> ExecutionContext:
    return ExecutionContext(
        "deps.test",
        root,
        root,
        Mode.INSPECT,
        Grants(
            frozenset({Effect.READ}),
            frozenset({root, *targets}),
            True,
        ),
        Budget(),
    )


def _write_node_project(root: Path, *, constraint: str = "^1.0.0") -> None:
    (root / "package.json").write_text(
        json.dumps(
            {
                "name": "fixture",
                "dependencies": {"foo": constraint},
                "devDependencies": {"dev-tool": "^3.0.0"},
            }
        ),
        encoding="utf-8",
    )
    (root / "package-lock.json").write_text(
        json.dumps(
            {
                "lockfileVersion": 3,
                "packages": {
                    "": {
                        "dependencies": {"foo": constraint},
                        "devDependencies": {"dev-tool": "^3.0.0"},
                    },
                    "node_modules/foo": {
                        "version": "1.2.0",
                        "license": "MIT",
                        "dependencies": {"bar": "^2.0.0"},
                    },
                    "node_modules/bar": {"version": "2.1.0", "license": "Apache-2.0"},
                    "node_modules/dev-tool": {
                        "version": "3.1.0",
                        "license": "BSD-2-Clause",
                    },
                },
            }
        ),
        encoding="utf-8",
    )


def test_dependency_tree_uses_lockfile_edges_and_depth(tmp_path: Path):
    _write_node_project(tmp_path)
    data = dict(dependencies.run_tree(_ctx(tmp_path), depth=2).data)
    assert data["ecosystems"] == ["JavaScript/TypeScript"]
    tree = data["tree"]
    assert tree[0]["name"] == "foo"
    assert tree[0]["children"][0]["name"] == "bar"
    assert "dev-tool" not in data["roots"]

    with_dev = dict(
        dependencies.run_tree(_ctx(tmp_path), depth=0, include_dev=True).data
    )
    assert "dev-tool" in with_dev["roots"]
    foo_tree = next(item for item in with_dev["tree"] if item["name"] == "foo")
    assert foo_tree["truncated"] is True


def test_dependency_compare_reports_added_removed_and_changed(tmp_path: Path):
    left = tmp_path / "left"
    right = tmp_path / "right"
    left.mkdir()
    right.mkdir()
    _write_node_project(left)
    _write_node_project(right, constraint="^2.0.0")
    (right / "package.json").write_text(
        json.dumps({"dependencies": {"foo": "^2.0.0", "new-package": "1.0.0"}}),
        encoding="utf-8",
    )
    lock = json.loads((right / "package-lock.json").read_text(encoding="utf-8"))
    lock["packages"][""].pop("devDependencies")
    lock["packages"].pop("node_modules/dev-tool")
    (right / "package-lock.json").write_text(json.dumps(lock), encoding="utf-8")
    ctx = _ctx(tmp_path, left, right)
    data = dict(dependencies.run_compare(ctx, "left", "right").data)
    assert any(item["name"] == "foo" for item in data["changed"])
    assert any(item["name"] == "dev-tool" for item in data["removed"])
    assert any(item["name"] == "new-package" for item in data["added"])


def test_dependency_conflicts_distinguish_mismatch_and_unsupported(tmp_path: Path):
    _write_node_project(tmp_path, constraint=">=2.0,<3.0")
    (tmp_path / "package.json").write_text(
        json.dumps({"dependencies": {"foo": "git+https://private.example/foo.git"}}),
        encoding="utf-8",
    )
    data = dict(dependencies.run_conflicts(_ctx(tmp_path)).data)
    assert any(item["kind"] == "version-mismatch" for item in data["confirmed"])
    assert any(item["name"] == "foo" for item in data["unsupported"])


def test_dependency_licenses_and_outdated_are_local_only(tmp_path: Path):
    _write_node_project(tmp_path)
    license_data = dict(dependencies.run_licenses(_ctx(tmp_path)).data)
    assert license_data["legal_compliance"] is False
    assert "foo" not in license_data["missing_or_unknown"]

    outdated = dict(dependencies.run_outdated(_ctx(tmp_path)).data)
    assert outdated["network"] == "disabled"
    assert outdated["latest_versions_available"] is False
    assert outdated["packages"][0]["status"] == "satisfied"


def test_dependency_unused_accounts_for_import_aliases_and_uncertainty(tmp_path: Path):
    (tmp_path / "pyproject.toml").write_text(
        "[project]\n"
        "dependencies = ['requests>=2', 'python-dotenv>=1']\n"
        "[tool.pytest]\n",
        encoding="utf-8",
    )
    (tmp_path / "app.py").write_text(
        "from dotenv import load_dotenv\nimport importlib\nload_dotenv()\n",
        encoding="utf-8",
    )
    data = dict(dependencies.run_unused(_ctx(tmp_path)).data)
    assert "python-dotenv" in data["used"]
    assert any(item["name"] == "requests" for item in data["uncertain"])
    assert data["automatic_removal_safe"] is False


def test_dependency_malformed_manifest_is_explicitly_incomplete(tmp_path: Path):
    (tmp_path / "package.json").write_text("{ malformed", encoding="utf-8")
    data = dict(dependencies.run_tree(_ctx(tmp_path)).data)
    assert data["complete"] is False
    assert data["manifest_errors"]


def test_dependency_registry_cli_and_interactive_registration():
    registry = compose()
    assert len(registry.entries) == 115
    assert {key for key in registry.entries if key.startswith("deps.")} == {
        "deps.tree",
        "deps.compare",
        "deps.conflicts",
        "deps.licenses",
        "deps.unused",
        "deps.outdated",
    }
    assert set(DEPENDENCY_WORKFLOW_DISPATCH) == {
        "deps.tree",
        "deps.compare",
        "deps.conflicts",
        "deps.licenses",
        "deps.unused",
        "deps.outdated",
    }
    result = CliRunner().invoke(app, ["deps", "compare", "--help"])
    assert result.exit_code == 0
    assert "--other" in result.stdout
