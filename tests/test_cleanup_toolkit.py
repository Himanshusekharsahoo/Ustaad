from __future__ import annotations

# Cleanup records are deliberately JSON-shaped and transaction stores are dynamic.
# pyright: reportUnknownArgumentType=false, reportUnknownVariableType=false, reportGeneralTypeIssues=false, reportAttributeAccessIssue=false, reportUnknownMemberType=false, reportUnknownParameterType=false, reportMissingParameterType=false
import hashlib
import json
import os
from pathlib import Path

import pytest
from typer.testing import CliRunner

from ustaad.cli import app, compose
from ustaad.core import Effect, Mode, transactions
from ustaad.core.contracts import ExecutionContext, Grants
from ustaad.core.limits import Budget
from ustaad.core.reporting import resolve_exit
from ustaad.exit_codes import ExitCode
from ustaad.presentation.cleanup_workflows import CLEANUP_WORKFLOW_DISPATCH
from ustaad.utilities import cleanup


def _ctx(root: Path) -> ExecutionContext:
    return ExecutionContext(
        "cleanup.test",
        root,
        root,
        Mode.INSPECT,
        Grants(frozenset({Effect.READ}), frozenset({root}), True),
        Budget(),
    )


def test_cleanup_scan_filters_empty_names_and_deduplicates_nested_candidates(
    tmp_path: Path,
):
    (tmp_path / "build" / "nested").mkdir(parents=True)
    (tmp_path / "build" / "nested" / "artifact.bin").write_bytes(b"123")
    (tmp_path / "dist").mkdir()
    (tmp_path / "empty-dist").mkdir()
    (tmp_path / ".pytest_cache").mkdir()
    (tmp_path / ".pytest_cache" / "state").write_text("cache", encoding="utf-8")
    (tmp_path / "node_modules").mkdir()
    (tmp_path / "node_modules" / "package.json").write_text("{}", encoding="utf-8")

    result = cleanup.run_scan(_ctx(tmp_path))
    data = dict(result.data)
    candidates = data["candidates"]
    assert [item["path"] for item in candidates] == [".pytest_cache", "build"]
    assert data["logical_size_bytes"] == 8
    assert {item["path"] for item in candidates}.isdisjoint({"dist", "empty-dist"})

    with_dependencies = cleanup.run_scan(_ctx(tmp_path), include_dependency=True)
    paths = {item["path"] for item in dict(with_dependencies.data)["candidates"]}
    assert "node_modules" in paths


def test_cleanup_preview_is_deterministic_and_read_only(tmp_path: Path):
    artifact = tmp_path / "dist" / "bundle.js"
    artifact.parent.mkdir()
    artifact.write_text("bundle", encoding="utf-8")
    before = artifact.read_bytes()

    result = cleanup.run_preview(_ctx(tmp_path), selected=("dist",))
    data = dict(result.data)
    assert data["plan"] == "cleanup-preview-v1"
    assert data["selected_count"] == 1
    assert data["mutation_enabled"] is False
    assert artifact.read_bytes() == before


def test_cleanup_nested_candidates_report_relationships_without_double_counting(
    tmp_path: Path,
):
    nested = tmp_path / "node_modules" / "pkg" / ".cache"
    nested.mkdir(parents=True)
    (nested / "item.bin").write_bytes(b"1234")
    (tmp_path / "node_modules" / "package.json").write_text(
        '{"dependencies": {"pkg": "1"}}', encoding="utf-8"
    )
    result = cleanup.run_scan(_ctx(tmp_path), include_dependency=True)
    data = dict(result.data)
    records = {item["path"]: item for item in data["candidates"]}
    assert "node_modules" in records
    assert "node_modules/pkg/.cache" in records
    assert records["node_modules/pkg/.cache"]["parent_candidate"] == "node_modules"
    assert "node_modules/pkg/.cache" in records["node_modules"]["nested_candidates"]
    assert data["logical_size_bytes"] == sum(
        item["logical_size_bytes"]
        for path, item in records.items()
        if path == "node_modules"
    )


def test_cleanup_scan_reports_truncation_and_preview_selected_bytes(tmp_path: Path):
    for name in ("build", "dist", "coverage"):
        (tmp_path / name).mkdir()
        (tmp_path / name / "x").write_bytes(b"xx")
    result = cleanup.run_scan(_ctx(tmp_path), limit=2)
    data = dict(result.data)
    assert data["candidate_count"] == 2
    assert data["discovered_candidate_count"] == 3
    assert data["candidates_truncated"] is True
    preview = cleanup.run_preview(_ctx(tmp_path), selected=("build", "dist"))
    preview_data = dict(preview.data)
    assert preview_data["selected_logical_size_bytes"] == 4


def test_cleanup_classification_is_conservative_and_validates_object_type(
    tmp_path: Path,
):
    (tmp_path / "build" / "output.bin").parent.mkdir()
    (tmp_path / "build" / "output.bin").write_bytes(b"generated")
    (tmp_path / "coverage.xml").write_text("<report />", encoding="utf-8")
    (tmp_path / "coverage.xml.dir").mkdir()
    (tmp_path / ".tox").mkdir()
    (tmp_path / ".tox" / "marker").write_text("synthetic", encoding="utf-8")

    default = dict(cleanup.run_scan(_ctx(tmp_path)).data)
    records = {item["path"]: item for item in default["candidates"]}
    assert records["build"]["confidence"] == "unverified"
    assert records["build"]["risk"] == "high"
    assert records["build"]["mutation_eligible"] is False
    assert "artifact-specific-evidence-unavailable" in records["build"]["evidence"]
    assert "coverage.xml" in records
    assert records["coverage.xml"]["type"] == "file"
    assert "coverage.xml.dir" not in records
    assert ".tox" not in records

    with_env = dict(cleanup.run_scan(_ctx(tmp_path), include_virtualenv=True).data)
    env = {item["path"]: item for item in with_env["candidates"]}[".tox"]
    assert env["category"] == "virtualenv"
    assert env["risk"] == "high"
    assert env["confidence"] == "unverified"


def test_cleanup_validates_artifact_evidence_and_downgrades_contradictions(
    tmp_path: Path,
):
    (tmp_path / "coverage.xml").write_text(
        '<coverage line-rate="1.0"><packages /></coverage>', encoding="utf-8"
    )
    (tmp_path / ".coverage").write_bytes(b"SQLite format 3\x00synthetic")
    (tmp_path / "bad-coverage.xml").write_text("not a candidate", encoding="utf-8")
    (tmp_path / "pytestdebug.log").write_text("pytest debug session", encoding="utf-8")

    records = {
        item["path"]: item
        for item in dict(cleanup.run_scan(_ctx(tmp_path)).data)["candidates"]
    }
    assert records["coverage.xml"]["confidence"] == "probable"
    assert "validated-coverage-xml" in records["coverage.xml"]["evidence"]
    assert records[".coverage"]["confidence"] == "probable"
    assert records["pytestdebug.log"]["confidence"] == "probable"

    (tmp_path / "coverage.xml").write_text("<wrong />", encoding="utf-8")
    contradicted = {
        item["path"]: item
        for item in dict(cleanup.run_scan(_ctx(tmp_path)).data)["candidates"]
    }["coverage.xml"]
    assert contradicted["confidence"] == "unverified"
    assert contradicted["risk"] == "high"
    assert "contradictory-coverage-format" in contradicted["evidence"]


def test_cleanup_validates_virtual_environment_marker_without_enabling_mutation(
    tmp_path: Path,
):
    env = tmp_path / "env"
    (env / "Scripts").mkdir(parents=True)
    (env / "Lib").mkdir()
    (env / "Scripts" / "python.exe").write_bytes(b"synthetic interpreter marker")
    (env / "pyvenv.cfg").write_text(
        "home = C:/Python\ninclude-system-site-packages = false\n",
        encoding="utf-8",
    )
    result = cleanup.run_scan(_ctx(tmp_path), include_virtualenv=True)
    record = {item["path"]: item for item in dict(result.data)["candidates"]}["env"]
    assert record["confidence"] == "probable"
    assert record["risk"] == "high"
    assert record["mutation_eligible"] is False


def test_cleanup_cache_validators_are_family_specific(tmp_path: Path):
    tag = "Signature: 8a477f597d28d172789f06886806bc55"
    pytest_cache = tmp_path / ".pytest_cache" / "v" / "cache"
    pytest_cache.mkdir(parents=True)
    (tmp_path / ".pytest_cache" / "CACHEDIR.TAG").write_text(tag, encoding="utf-8")
    (pytest_cache / "nodeids").write_text("[]", encoding="utf-8")

    (tmp_path / ".ruff_cache").mkdir()
    (tmp_path / ".ruff_cache" / "CACHEDIR.TAG").write_text(tag, encoding="utf-8")
    (tmp_path / "pyproject.toml").write_text(
        "[tool.ruff]\nline-length = 88\n", encoding="utf-8"
    )

    (tmp_path / ".mypy_cache" / "3.12").mkdir(parents=True)
    (tmp_path / ".mypy_cache" / "meta.json").write_text("{}", encoding="utf-8")
    (tmp_path / "mypy.ini").write_text("[mypy]\n", encoding="utf-8")
    (tmp_path / ".cache").mkdir()
    (tmp_path / ".cache" / "CACHEDIR.TAG").write_text(tag, encoding="utf-8")

    records = {
        item["path"]: item
        for item in dict(cleanup.run_scan(_ctx(tmp_path)).data)["candidates"]
    }
    assert records[".pytest_cache"]["confidence"] == "probable"
    assert records[".ruff_cache"]["confidence"] == "probable"
    assert records[".mypy_cache"]["confidence"] == "probable"
    assert records[".cache"]["confidence"] == "unverified"
    assert records[".cache"]["risk"] == "high"


def test_cleanup_python_bytecode_exclusion_is_preserved(tmp_path: Path):
    bytecode = tmp_path / "__pycache__"
    bytecode.mkdir()
    (bytecode / "module.cpython-312.pyc").write_bytes(b"not inspected")
    result = dict(cleanup.run_scan(_ctx(tmp_path)).data)
    assert "__pycache__" not in {item["path"] for item in result["candidates"]}
    assert any(item["path"] == "__pycache__" for item in result["exclusions"])


def test_cleanup_build_and_testing_validators_require_specific_evidence(tmp_path: Path):
    (tmp_path / "pyproject.toml").write_text(
        "[build-system]\nrequires=[]\n[tool.pytest]\n",
        encoding="utf-8",
    )
    (tmp_path / "build").mkdir()
    (tmp_path / "build" / "output.whl").write_bytes(b"synthetic")
    (tmp_path / "dist").mkdir()
    (tmp_path / "dist" / "package.whl").write_bytes(b"synthetic")
    (tmp_path / "Cargo.toml").write_text("[package]\nname='x'\n", encoding="utf-8")
    (tmp_path / "target" / "debug").mkdir(parents=True)
    (tmp_path / "target" / "debug" / "app.exe").write_bytes(b"synthetic")
    (tmp_path / "coverage").mkdir()
    (tmp_path / "coverage" / "coverage.xml").write_text(
        '<coverage line-rate="1" />', encoding="utf-8"
    )
    (tmp_path / ".coveragerc").write_text("[coverage:run]\n", encoding="utf-8")
    (tmp_path / "htmlcov").mkdir()
    (tmp_path / "htmlcov" / "index.html").write_text(
        "coverage report", encoding="utf-8"
    )
    (tmp_path / "htmlcov" / "style.css").write_text("", encoding="utf-8")
    (tmp_path / "package.json").write_text('{"next":"1", "nuxt":"1"}', encoding="utf-8")
    for name, marker in ((".next", "BUILD_ID"), (".nuxt", "server.mjs")):
        (tmp_path / name / marker).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name / marker).write_text("synthetic", encoding="utf-8")
    (tmp_path / "test-results").mkdir()
    (tmp_path / "test-results" / "results.xml").write_text(
        '<testsuite tests="1" />', encoding="utf-8"
    )
    (tmp_path / "allure-results").mkdir()
    (tmp_path / "allure-results" / "abc-result.json").write_text(
        '{"uuid":"abc", "status":"passed"}', encoding="utf-8"
    )

    records = {
        item["path"]: item
        for item in dict(cleanup.run_scan(_ctx(tmp_path)).data)["candidates"]
    }
    for name in (
        "build",
        "dist",
        "target",
        "coverage",
        "htmlcov",
        ".next",
        ".nuxt",
        "test-results",
        "allure-results",
    ):
        assert records[name]["confidence"] == "probable", name
        assert records[name]["mutation_eligible"] is False

    (tmp_path / "build" / "output.whl").unlink()
    (tmp_path / "build" / "user.txt").write_text("handwritten", encoding="utf-8")
    generic = {
        item["path"]: item
        for item in dict(cleanup.run_scan(_ctx(tmp_path)).data)["candidates"]
    }["build"]
    assert generic["confidence"] == "unverified"


def test_cleanup_dependency_and_environment_validators_require_opt_in_and_context(
    tmp_path: Path,
):
    node_modules = tmp_path / "node_modules" / "pkg"
    node_modules.mkdir(parents=True)
    (node_modules / "package.json").write_text("{}", encoding="utf-8")
    (tmp_path / "package.json").write_text(
        '{"dependencies":{"pkg":"1"}}', encoding="utf-8"
    )
    (tmp_path / "package-lock.json").write_text(
        '{"lockfileVersion":3}', encoding="utf-8"
    )
    vendor = tmp_path / "vendor"
    vendor.mkdir()
    (vendor / "autoload.php").write_text("<?php", encoding="utf-8")
    (tmp_path / "composer.json").write_text('{"require":{"x":"1"}}', encoding="utf-8")
    (tmp_path / "composer.lock").write_text('{"packages":[]}', encoding="utf-8")
    for name in ("venv", ".tox", ".nox"):
        root = tmp_path / name
        (root / "Scripts").mkdir(parents=True)
        (root / "Scripts" / "python.exe").write_bytes(b"synthetic")
        (root / "Lib").mkdir()
        (root / "pyvenv.cfg").write_text(
            "home = C:/Python\ninclude-system-site-packages = false\n",
            encoding="utf-8",
        )
    (tmp_path / "tox.ini").write_text("[tox]\nenvlist=py\n", encoding="utf-8")
    (tmp_path / "noxfile.py").write_text("def session(s): pass\n", encoding="utf-8")

    default = {
        item["path"]: item
        for item in dict(cleanup.run_scan(_ctx(tmp_path)).data)["candidates"]
    }
    assert "node_modules" not in default
    assert "venv" not in default
    assert ".tox" not in default
    assert ".nox" not in default

    dependencies = {
        item["path"]: item
        for item in dict(
            cleanup.run_scan(_ctx(tmp_path), include_dependency=True).data
        )["candidates"]
    }
    assert dependencies["node_modules"]["confidence"] == "probable"
    assert dependencies["vendor"]["confidence"] == "probable"
    assert dependencies["node_modules"]["risk"] == "high"

    environments = {
        item["path"]: item
        for item in dict(
            cleanup.run_scan(_ctx(tmp_path), include_virtualenv=True).data
        )["candidates"]
    }
    assert environments["venv"]["confidence"] == "probable"
    assert environments[".tox"]["confidence"] == "probable"
    assert environments[".nox"]["confidence"] == "probable"
    assert all(item["mutation_eligible"] is False for item in environments.values())


def test_cleanup_execute_refuses_before_any_mutation(tmp_path: Path):
    marker = tmp_path / "build" / "output"
    marker.parent.mkdir()
    marker.write_text("keep", encoding="utf-8")

    result = cleanup.run_execute(_ctx(tmp_path), confirm=True)
    assert result.errors
    assert any(item.kind == "mutation-disabled" for item in result.findings)
    assert marker.exists()


def _snapshot(root: Path):
    records = {}
    for path in sorted(root.rglob("*")):
        info = path.lstat()
        records[path.relative_to(root).as_posix()] = (
            info.st_mode,
            info.st_size,
            info.st_dev,
            info.st_ino,
            info.st_nlink,
            info.st_mtime_ns,
            hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None,
        )
    return records


def _deny_access(monkeypatch, forbidden: set[Path]):
    calls: list[str] = []

    def deny(label):
        def blocked(*args, **kwargs):
            calls.append(label)
            raise AssertionError(f"disabled Cleanup accessed {label}")

        return blocked

    for method in (
        "__init__",
        "list_all",
        "load_validated",
        "save_record",
        "acquire_lock",
    ):
        monkeypatch.setattr(transactions.TransactionJournalStore, method, deny(method))
    for method in ("_root", "_scan", "traverse_read_only", "is_protected_path"):
        monkeypatch.setattr(cleanup, method, deny(method))
    monkeypatch.setattr(transactions, "execute_transaction_plan", deny("transaction"))
    monkeypatch.setattr(transactions, "_move_file_nonclobber", deny("relocation"))
    for method in ("rename", "replace", "unlink", "remove", "mkdir", "rmdir"):
        monkeypatch.setattr(os, method, deny(method))

    def guard_path(method):
        original = getattr(Path, method)

        def checked(path, *args, **kwargs):
            if path in forbidden:
                return deny(method)()
            return original(path, *args, **kwargs)

        return checked

    for method in ("resolve", "stat", "lstat", "open", "iterdir"):
        monkeypatch.setattr(Path, method, guard_path(method))
    return calls


DISABLED_CASES = (
    ("execute", {}, ()),
    ("execute", {"confirm": True}, ("--confirm",)),
    ("history", {}, ()),
    ("restore", {}, ()),
    ("restore", {"transaction_id": "synthetic-id"}, ("synthetic-id",)),
    (
        "restore",
        {"transaction_id": "synthetic-id", "confirm": True},
        ("synthetic-id", "--confirm"),
    ),
)


@pytest.mark.parametrize(("name", "options", "args"), DISABLED_CASES)
def test_cleanup_disabled_handlers_have_no_access(
    tmp_path: Path, monkeypatch, name, options, args
):
    target = tmp_path / "candidate"
    target.mkdir()
    (target / "artifact").write_bytes(b"synthetic")
    recovery = tmp_path / "recorded-destination"
    recovery.write_bytes(b"synthetic recovery marker")
    before = _snapshot(tmp_path)
    with monkeypatch.context() as patch:
        calls = _deny_access(patch, {target, recovery})
        result = getattr(cleanup, f"run_{name}")(_ctx(tmp_path), str(target), **options)
    assert calls == []
    assert resolve_exit(result) == ExitCode.SAFETY_REFUSAL
    data = dict(result.data)
    assert data["mutation_enabled"] is False
    assert data["operation_attempted"] is False
    assert "disabled" in data["disabled_reason"].lower()
    if name == "history":
        assert data["history_available"] is False
        assert data.get("history_present") is None
    else:
        assert data["confirmed"] is options.get("confirm", False)
    assert _snapshot(tmp_path) == before


@pytest.mark.parametrize(("name", "options", "args"), DISABLED_CASES)
@pytest.mark.parametrize("output_format", ("human", "json"))
def test_cleanup_disabled_cli_has_no_access(
    tmp_path: Path, monkeypatch, name, options, args, output_format
):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "pyproject.toml").write_text("", encoding="utf-8")
    target = workspace / "candidate"
    target.mkdir()
    (target / "artifact").write_bytes(b"synthetic")
    recovery = workspace / "recorded-destination"
    recovery.write_bytes(b"synthetic recovery marker")
    home = tmp_path / "home"
    home.mkdir()
    for var in (
        "USERPROFILE",
        "HOME",
        "LOCALAPPDATA",
        "APPDATA",
        "XDG_CONFIG_HOME",
        "XDG_STATE_HOME",
        "XDG_CACHE_HOME",
    ):
        monkeypatch.setenv(var, str(home))
    monkeypatch.chdir(workspace)
    before = _snapshot(tmp_path)
    command = [
        "cleanup",
        name,
        *([str(target)] if name == "execute" else []),
        *args,
        "--format",
        output_format,
    ]
    with monkeypatch.context() as patch:
        calls = _deny_access(patch, {target, recovery})
        result = CliRunner().invoke(app, command)
    assert calls == []
    assert result.exit_code == 4, result.output
    if output_format == "json":
        payload = json.loads(result.stdout)
        assert payload["schema_version"] == "1.0"
        assert payload["status"] == "refused"
        assert payload["exit_code"] == 4
        assert payload["data"]["mutation_enabled"] is False
        assert payload["data"]["operation_attempted"] is False
        assert "disabled" in payload["data"]["disabled_reason"].lower()
        assert not payload["results"]
        assert payload["errors"][0]["code"] == 4
    else:
        assert "disabled" in result.output.lower()
    assert _snapshot(tmp_path) == before


def test_cleanup_registry_cli_and_interactive_registration():
    registry = compose()
    assert len(registry.entries) == 115
    assert {key for key in registry.entries if key.startswith("cleanup.")} == {
        "cleanup.scan",
        "cleanup.preview",
        "cleanup.execute",
        "cleanup.history",
        "cleanup.restore",
    }
    assert set(CLEANUP_WORKFLOW_DISPATCH) == {
        "cleanup.scan",
        "cleanup.preview",
        "cleanup.execute",
        "cleanup.history",
        "cleanup.restore",
    }
    result = CliRunner().invoke(app, ["cleanup", "preview", "--help"])
    assert result.exit_code == 0
    assert "--select" in result.stdout
    assert "--include-dependencies" in result.stdout
