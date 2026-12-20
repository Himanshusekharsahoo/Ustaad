from __future__ import annotations

# Secret findings are intentionally dynamic JSON-shaped records.
# pyright: reportUnknownArgumentType=false, reportUnknownVariableType=false, reportGeneralTypeIssues=false, reportUnknownMemberType=false, reportUnknownParameterType=false, reportMissingParameterType=false
import json
import subprocess
from pathlib import Path

from typer.testing import CliRunner

from ustaad.cli import app, compose
from ustaad.core import Effect, Mode
from ustaad.core.contracts import ExecutionContext, Grants
from ustaad.core.limits import Budget, Limits
from ustaad.presentation.secrets_workflows import SECRETS_WORKFLOW_DISPATCH
from ustaad.utilities import secrets


def _ctx(
    root: Path,
    *targets: Path,
    mode: Mode = Mode.INSPECT,
    budget: Budget | None = None,
) -> ExecutionContext:
    return ExecutionContext(
        "secrets.test",
        root,
        root,
        mode,
        Grants(
            frozenset({Effect.READ, Effect.CREATE}),
            frozenset({root, *targets}),
            True,
        ),
        budget or Budget(),
    )


def test_secret_scan_detects_without_retaining_values_or_snippets(tmp_path: Path):
    secret_value = "AKIAABCDEFGHIJKLMNOP"
    source = tmp_path / "config.py"
    source.write_text(
        "# AKIAABCDEFGHIJKLMNOP\n"
        f"AWS_ACCESS_KEY_ID = {secret_value}\n"
        'password = "change_me"\n'
        "PRIVATE_KEY = '-----BEGIN PRIVATE KEY-----'\n",
        encoding="utf-8",
    )

    result = secrets.run_scan(_ctx(tmp_path))
    payload = json.dumps(dict(result.data), sort_keys=True)
    records = dict(result.data)["findings"]
    assert any(item["rule_id"] == "aws-access-key" for item in records)
    assert any(item["status"] == "placeholder" for item in records)
    assert any(item["rule_id"] == "private-key" for item in records)
    assert secret_value not in payload
    assert secret_value not in str(result)
    assert "AWS_ACCESS_KEY_ID" not in payload
    assert dict(result.data)["complete"] is True


def test_secret_scan_ignores_comments_and_reports_false_positive_placeholders(
    tmp_path: Path,
):
    (tmp_path / "example.env").write_text(
        "# password = ACTUAL_SHOULD_NOT_MATCH\n"
        "API_KEY=example\n"
        "TOKEN=${TOKEN_FROM_SECRET_STORE}\n",
        encoding="utf-8",
    )
    data = dict(secrets.run_scan(_ctx(tmp_path)).data)
    records = data["findings"]
    assert records
    assert all(item["status"] == "placeholder" for item in records)
    assert all(item["severity"] == "info" for item in records)


def test_secret_scan_reports_binary_and_budget_skips(tmp_path: Path):
    (tmp_path / "binary.dat").write_bytes(b"\x00\xffsecret")
    (tmp_path / "large.txt").write_bytes(b"x" * 32)
    result = secrets.run_scan(_ctx(tmp_path, budget=Budget(Limits(input_bytes=16))))
    data = dict(result.data)
    reasons = {item["reason"] for item in data["skipped"]}
    assert "oversized" in reasons or "binary" in reasons
    assert data["complete"] is False


def _git(*args: str, cwd: Path) -> None:
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True)


def test_staged_scan_uses_index_not_working_tree(tmp_path: Path):
    _git("init", cwd=tmp_path)
    _git("config", "user.email", "test@example.invalid", cwd=tmp_path)
    _git("config", "user.name", "Ustaad Test", cwd=tmp_path)
    source = tmp_path / "app.py"
    source.write_text("safe = True\n", encoding="utf-8")
    _git("add", "app.py", cwd=tmp_path)
    source.write_text("password = AKIAABCDEFGHIJKLMNOP\n", encoding="utf-8")

    staged = secrets.run_staged(_ctx(tmp_path), ".")
    staged_data = dict(staged.data)
    assert staged_data["scope"] == "git-index-staged-content"
    assert staged_data["finding_count"] == 0

    working = secrets.run_scan(_ctx(tmp_path), ".")
    working_count = dict(working.data)["finding_count"]
    assert isinstance(working_count, int) and working_count >= 1


def test_staged_scan_detects_index_content_without_leaking_value(tmp_path: Path):
    _git("init", cwd=tmp_path)
    _git("config", "user.email", "test@example.invalid", cwd=tmp_path)
    _git("config", "user.name", "Ustaad Test", cwd=tmp_path)
    secret_value = "ghp_abcdefghijklmnopqrstuvwxyz123456"
    (tmp_path / "token.txt").write_text(secret_value, encoding="utf-8")
    _git("add", "token.txt", cwd=tmp_path)

    result = secrets.run_staged(_ctx(tmp_path), ".")
    payload = json.dumps(dict(result.data))
    assert dict(result.data)["finding_count"] == 1
    assert secret_value not in payload


def test_secret_report_export_preview_and_execute_are_safe(tmp_path: Path):
    value = "AKIAABCDEFGHIJKLMNOP"
    (tmp_path / "settings.env").write_text(f"KEY={value}\n", encoding="utf-8")
    output = tmp_path / "reports" / "secrets.json"
    output.parent.mkdir()
    preview = secrets.run_report(
        _ctx(tmp_path, output, mode=Mode.PREVIEW),
        ".",
        output=str(output),
    )
    assert preview.preview is True
    assert not output.exists()

    executed = secrets.run_report(
        _ctx(tmp_path, output, mode=Mode.EXECUTE),
        ".",
        output=str(output),
    )
    assert not executed.errors
    assert output.exists()
    assert value not in output.read_text(encoding="utf-8")

    collision = secrets.run_report(
        _ctx(tmp_path, output, mode=Mode.EXECUTE),
        ".",
        output=str(output),
    )
    assert collision.errors


def test_secret_registry_cli_and_interactive_registration():
    registry = compose()
    assert len(registry.entries) == 115
    assert {key for key in registry.entries if key.startswith("secrets.")} == {
        "secrets.scan",
        "secrets.staged",
        "secrets.report",
    }
    assert set(SECRETS_WORKFLOW_DISPATCH) == {
        "secrets.scan",
        "secrets.staged",
        "secrets.report",
    }
    result = CliRunner().invoke(app, ["secrets", "report", "--help"])
    assert result.exit_code == 0
    assert "--output" in result.stdout
    assert "--staged" in result.stdout
