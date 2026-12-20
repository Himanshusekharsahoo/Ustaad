from __future__ import annotations

# psutil structures and platform data are intentionally dynamic.
# pyright: reportUnknownArgumentType=false, reportUnknownVariableType=false, reportGeneralTypeIssues=false, reportIndexIssue=false, reportOperatorIssue=false, reportUnknownParameterType=false, reportMissingParameterType=false, reportUnknownMemberType=false
# pyright: reportArgumentType=false
from pathlib import Path

import psutil
from typer.testing import CliRunner

from ustaad.cli import app, compose
from ustaad.core import Effect, Mode
from ustaad.core.contracts import ExecutionContext, Grants
from ustaad.core.limits import Budget
from ustaad.presentation.system_workflows import SYSTEM_WORKFLOW_DISPATCH
from ustaad.utilities import system


def _ctx(root: Path) -> ExecutionContext:
    return ExecutionContext(
        "system.test",
        root,
        root,
        Mode.INSPECT,
        Grants(frozenset({Effect.READ}), frozenset({root}), True),
        Budget(),
    )


def test_system_collectors_return_bounded_read_only_data(tmp_path: Path):
    ctx = _ctx(tmp_path)
    info = dict(system.run_info(ctx).data)
    memory = dict(system.run_memory(ctx, limit=2).data)
    processes = dict(system.run_processes(ctx, limit=2).data)
    assert info["os"]["system"]
    assert len(memory["top_processes"]) <= 2
    assert len(processes["processes"]) <= 2
    assert all(
        "cmdline" not in item and "environ" not in item
        for item in processes["processes"]
    )


def test_system_ports_reports_access_denied_without_failure(
    tmp_path: Path, monkeypatch
):
    def denied(*_args, **_kwargs):
        raise psutil.AccessDenied()

    monkeypatch.setattr(system.psutil, "net_connections", denied)
    result = system.run_ports(_ctx(tmp_path))
    assert not result.errors
    assert dict(result.data)["available"] is False
    assert any(item.kind == "port-access-denied" for item in result.findings)


def test_system_tools_use_bounded_allowlisted_probes(tmp_path: Path):
    data = dict(system.run_tools(_ctx(tmp_path), tools=("python", "not-a-tool")).data)
    assert data["tools"]["python"]["available"] is True
    assert "not-a-tool" not in data["tools"]


def test_system_registry_cli_and_interactive_registration():
    registry = compose()
    assert len(registry.entries) == 115
    assert set(SYSTEM_WORKFLOW_DISPATCH) == {
        "system.info",
        "system.disk",
        "system.memory",
        "system.ports",
        "system.processes",
        "system.tools",
        "system.doctor",
    }
    result = CliRunner().invoke(app, ["system", "processes", "--help"])
    assert result.exit_code == 0
    assert "--limit" in result.stdout


def test_system_info_handles_absent_and_unavailable_cpu_freq(
    tmp_path: Path, monkeypatch
) -> None:
    ctx = _ctx(tmp_path)
    monkeypatch.delattr(system.psutil, "cpu_freq", raising=False)
    absent = dict(system.run_info(ctx).data)
    assert absent["cpu"]["frequency_mhz"] is None
    assert absent["cpu"]["logical_cores"] is not None

    monkeypatch.setattr(system.psutil, "cpu_freq", lambda: None, raising=False)
    none_freq = dict(system.run_info(ctx).data)
    assert none_freq["cpu"]["frequency_mhz"] is None

    def fail_freq():
        raise OSError("cpu freq unavailable")

    monkeypatch.setattr(system.psutil, "cpu_freq", fail_freq, raising=False)
    err_freq = dict(system.run_info(ctx).data)
    assert err_freq["cpu"]["frequency_mhz"] is None
