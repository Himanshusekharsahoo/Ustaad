"""Focused API Toolkit transport, safety, redaction, and registration tests."""

from __future__ import annotations

# The API engine intentionally uses bounded JSON-shaped records.
# pyright: reportUnknownArgumentType=false, reportUnknownVariableType=false, reportGeneralTypeIssues=false, reportUnknownMemberType=false, reportUnknownParameterType=false, reportIndexIssue=false, reportMissingParameterType=false, reportUnknownLambdaType=false, reportArgumentType=false
import json
from pathlib import Path

import httpx
from typer.testing import CliRunner

from ustaad.cli import app, compose
from ustaad.commands import registered_descriptors
from ustaad.core import Effect, Mode
from ustaad.core.contracts import ExecutionContext, Grants
from ustaad.core.limits import Budget
from ustaad.presentation.api_workflows import API_WORKFLOW_DISPATCH
from ustaad.utilities import api


def _ctx(
    root: Path,
    *targets: Path,
    network: bool = False,
    mode: Mode | None = None,
) -> ExecutionContext:
    effects = {Effect.READ}
    if network:
        effects.add(Effect.NETWORK)
    selected_mode = mode or (Mode.EXECUTE if network else Mode.INSPECT)
    return ExecutionContext(
        "api.test",
        root,
        root,
        selected_mode,
        Grants(frozenset(effects), frozenset({root, *targets}), True),
        Budget(),
    )


def _transport(monkeypatch, handler):
    calls: list[httpx.Request] = []
    original_client = httpx.Client

    def wrapped(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return handler(request)

    def factory(**kwargs: object) -> httpx.Client:
        kwargs.pop("transport", None)
        return original_client(transport=httpx.MockTransport(wrapped), **kwargs)

    monkeypatch.setattr(api.httpx, "Client", factory)
    return calls


def _data(result) -> dict[str, object]:
    return dict(result.data)


def test_request_requires_explicit_network_and_preview_does_not_call_transport(
    tmp_path: Path, monkeypatch
) -> None:
    calls = _transport(
        monkeypatch,
        lambda request: httpx.Response(200, json={"ok": True}, request=request),
    )
    refused = api.run_request(
        _ctx(tmp_path), "http://localhost:8000/health", network=False
    )
    assert refused.errors[0].kind == "network-authorization"
    planned = api.run_request(
        _ctx(tmp_path, network=True, mode=Mode.PREVIEW),
        "http://localhost:8000/health",
        network=True,
        preview=True,
    )
    assert _data(planned)["response"] == {
        "endpoint": "http://localhost:8000/health",
        "method": "GET",
        "planned": True,
        "network_performed": False,
    }
    assert calls == []


def test_request_redacts_credentials_sensitive_query_headers_and_json(
    tmp_path: Path, monkeypatch
) -> None:
    secret = "synthetic-api-secret"
    _transport(
        monkeypatch,
        lambda request: httpx.Response(
            200,
            json={"ok": True, "token": secret, "nested": {"password": secret}},
            headers={"X-Api-Key": secret, "Content-Type": "application/json"},
            request=request,
        ),
    )
    result = api.run_request(
        _ctx(tmp_path, network=True),
        f"http://localhost:8000/health?token={secret}",
        headers=(f"X-Api-Key: {secret}",),
        bearer=secret,
        query=(f"password={secret}",),
        network=True,
    )
    rendered = json.dumps(_data(result), sort_keys=True)
    assert result.errors == ()
    assert secret not in rendered
    assert "[redacted]" in rendered


def test_declarative_test_assertions_and_health_classification(
    tmp_path: Path, monkeypatch
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        status = 500 if request.url.path.endswith("/bad") else 200
        return httpx.Response(
            status,
            json={"ok": status == 200, "id": 3},
            headers={"Content-Type": "application/json"},
            request=request,
        )

    _transport(monkeypatch, handler)
    definition = tmp_path / "tests.json"
    definition.write_text(
        json.dumps(
            {
                "tests": [
                    {
                        "name": "healthy",
                        "request": {"url": "http://localhost:8000/ok"},
                        "assert": {
                            "status": 200,
                            "json": {"ok": True, "id": 3},
                            "schema": {
                                "type": "object",
                                "required": ["id"],
                            },
                        },
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    tested = api.run_test(
        _ctx(tmp_path, definition, network=True), str(definition), network=True
    )
    assert _data(tested)["passed"] == 1
    healthy = api.run_health(
        _ctx(tmp_path, network=True),
        "http://localhost:8000/ok",
        endpoints=("http://localhost:8000/bad",),
        expected_status=200,
        network=True,
    )
    assert _data(healthy)["count"] == 2
    assert {finding.kind for finding in healthy.findings} == {
        "health-assertion",
        "http-failure",
    }


def test_compare_validate_and_remote_schema_refusal(tmp_path: Path) -> None:
    left = tmp_path / "left.json"
    right = tmp_path / "right.json"
    left.write_text(
        json.dumps({"status": 200, "body_json": {"id": "wrong"}}),
        encoding="utf-8",
    )
    right.write_text(
        json.dumps({"status": 201, "body_json": {"id": 3}}),
        encoding="utf-8",
    )
    context = _ctx(tmp_path, left, right)
    compared = api.run_compare(context, str(left), other=str(right))
    assert {item["kind"] for item in _data(compared)["differences"]} >= {
        "status",
        "json",
    }
    invalid = api.run_validate(
        context,
        str(left),
        schema=json.dumps(
            {
                "type": "object",
                "properties": {"id": {"type": "integer"}},
                "required": ["id"],
            }
        ),
    )
    assert _data(invalid)["valid"] is False
    assert _data(invalid)["errors"][0]["path"] == "id"
    remote = api.run_validate(
        context,
        str(left),
        schema=json.dumps({"$ref": "https://schemas.example.invalid/schema"}),
    )
    assert remote.errors
    assert remote.errors[0].kind == "remote-schema-ref"


def test_benchmark_is_bounded_and_refuses_state_changing_methods(
    tmp_path: Path, monkeypatch
) -> None:
    calls = _transport(
        monkeypatch,
        lambda request: httpx.Response(200, text="ok", request=request),
    )
    benchmark = api.run_benchmark(
        _ctx(tmp_path, network=True),
        "http://localhost:8000/ping",
        count=3,
        concurrency=2,
        network=True,
    )
    assert _data(benchmark)["requests"] == 3
    assert _data(benchmark)["success_rate"] == 1.0
    assert len(calls) == 3
    refused = api.run_benchmark(
        _ctx(tmp_path, network=True),
        "http://localhost:8000/ping",
        method="POST",
        network=True,
    )
    assert refused.errors[0].kind == "benchmark-method"


def test_api_registry_cli_and_interactive_integration(tmp_path: Path) -> None:
    registry = compose()
    assert len(registry.entries) == 115
    assert {
        descriptor.id
        for descriptor in registered_descriptors()
        if descriptor.id.startswith("api.")
    } == {
        "api.request",
        "api.test",
        "api.health",
        "api.compare",
        "api.validate",
        "api.benchmark",
    }
    assert set(API_WORKFLOW_DISPATCH) == {
        "api.request",
        "api.test",
        "api.health",
        "api.compare",
        "api.validate",
        "api.benchmark",
    }
    result = CliRunner().invoke(
        app,
        [
            "api",
            "request",
            "http://localhost:8000/ping",
            "--format",
            "json",
        ],
        env={"NO_COLOR": "1"},
    )
    assert result.exit_code != 0
    assert "network" in result.stdout.casefold()
