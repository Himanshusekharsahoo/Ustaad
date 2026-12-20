from __future__ import annotations

# API payloads are bounded and redacted; callbacks follow existing dynamic patterns.
# pyright: reportUnknownVariableType=false, reportUnknownArgumentType=false, reportArgumentType=false, reportUnknownParameterType=false, reportUnknownMemberType=false, reportRedeclaration=false
from pathlib import Path
from typing import Annotated

import typer

from ustaad.core import Effect, Mode
from ustaad.core.contracts import CommandResult, ExecutionContext, Grants
from ustaad.core.registry import CommandDescriptor
from ustaad.utilities import api as engine


def _handle(name: str, data: dict[str, object], ctx: ExecutionContext) -> CommandResult:
    values = dict(data)
    target = str(values.pop("target", "."))
    return getattr(engine, "run_" + name)(ctx, target, **values)


def _descriptor(name: str) -> CommandDescriptor:
    return CommandDescriptor(
        "api",
        name,
        "API " + name,
        lambda value: value,
        lambda value, ctx, command=name: _handle(command, value, ctx),
        capabilities=Grants(
            frozenset({Effect.READ, Effect.NETWORK}), frozenset(), True
        ),
        formats=("human", "json"),
    )


API_DESCRIPTORS = tuple(
    _descriptor(name)
    for name in ("request", "test", "health", "compare", "validate", "benchmark")
)
api_app = typer.Typer(
    name="api",
    help="Explicitly authorized, bounded API testing.",
    no_args_is_help=True,
    add_completion=False,
)


def _dispatch(name: str, values: dict[str, object], output_format: str) -> None:
    import sys

    from ustaad.cli import compose, dispatch

    target = str(values.get("target", "."))
    target_path = (
        Path.cwd()
        if target.casefold().startswith(("http://", "https://"))
        else (
            Path(target) if Path(target).is_absolute() else Path.cwd() / target
        ).resolve()
    )
    targets = {target_path}
    for key in ("body_file", "schema_file"):
        value = values.get(key)
        if isinstance(value, str) and value:
            path = Path(value) if Path(value).is_absolute() else Path.cwd() / value
            targets.add(path.resolve())
    other = values.get("other")
    if isinstance(other, str) and not other.casefold().startswith(
        ("http://", "https://")
    ):
        path = Path(other) if Path(other).is_absolute() else Path.cwd() / other
        targets.add(path.resolve())
    network = bool(values.get("network", False))
    preview = bool(values.get("preview", False))
    effects = {Effect.READ}
    if network:
        effects.add(Effect.NETWORK)
    mode = Mode.PREVIEW if preview else Mode.EXECUTE if network else Mode.INSPECT
    code = dispatch(
        compose(),
        f"api.{name}",
        values,
        cwd=Path.cwd(),
        root=Path.cwd(),
        output=sys.stdout.buffer,
        diagnostic=sys.stderr.buffer,
        mode=mode,
        grants=Grants(frozenset(effects), frozenset(targets), True),
        options={"format": "human" if output_format == "plain" else output_format},
    )
    raise typer.Exit(code=int(code))


def _format_option() -> str:
    return typer.Option(
        "human",
        "--format",
        metavar="[plain|human|json]",
        help="Result output format: plain, human, or json.",
    )


@api_app.command("request")
def request(
    target: str = typer.Argument(...),
    method: str = typer.Option("GET", "--method"),
    header: Annotated[list[str] | None, typer.Option("--header")] = None,
    query: Annotated[list[str] | None, typer.Option("--query")] = None,
    bearer: str | None = typer.Option(None, "--bearer"),
    basic_user: str | None = typer.Option(None, "--basic-user"),
    basic_password: str | None = typer.Option(None, "--basic-password"),
    body: str | None = typer.Option(None, "--body"),
    json_body: str | None = typer.Option(None, "--json-body"),
    body_file: str | None = typer.Option(None, "--body-file"),
    timeout: float = typer.Option(10.0, "--timeout", min=0.1, max=30.0),
    confirm: bool = typer.Option(False, "--confirm"),
    network: bool = typer.Option(False, "--network"),
    allow_host: Annotated[list[str] | None, typer.Option("--allow-host")] = None,
    preview: bool = typer.Option(False, "--preview"),
    output_format: str = _format_option(),
) -> None:
    _dispatch(
        "request",
        {
            "target": target,
            "method": method,
            "headers": tuple(header or ()),
            "query": tuple(query or ()),
            "bearer": bearer,
            "basic_user": basic_user,
            "basic_password": basic_password,
            "body": body,
            "json_body": json_body,
            "body_file": body_file,
            "timeout": timeout,
            "confirm": confirm,
            "network": network,
            "allow_hosts": tuple(allow_host or ()),
            "preview": preview,
        },
        output_format,
    )


@api_app.command("test")
def test(
    target: str = typer.Argument(..., help="Authorized JSON test definition file."),
    confirm: bool = typer.Option(False, "--confirm"),
    network: bool = typer.Option(False, "--network"),
    allow_host: Annotated[list[str] | None, typer.Option("--allow-host")] = None,
    preview: bool = typer.Option(False, "--preview"),
    output_format: str = _format_option(),
) -> None:
    _dispatch(
        "test",
        {
            "target": target,
            "confirm": confirm,
            "network": network,
            "allow_hosts": tuple(allow_host or ()),
            "preview": preview,
        },
        output_format,
    )


@api_app.command("health")
def health(
    target: str = typer.Argument(...),
    endpoint: Annotated[list[str] | None, typer.Option("--endpoint")] = None,
    expected_status: int | None = typer.Option(
        None, "--expected-status", min=100, max=599
    ),
    assert_json: str | None = typer.Option(
        None, "--assert-json", help="JSON response assertions."
    ),
    timeout: float = typer.Option(10.0, "--timeout", min=0.1, max=30.0),
    network: bool = typer.Option(False, "--network"),
    allow_host: Annotated[list[str] | None, typer.Option("--allow-host")] = None,
    preview: bool = typer.Option(False, "--preview"),
    output_format: str = _format_option(),
) -> None:
    _dispatch(
        "health",
        {
            "target": target,
            "endpoints": tuple(endpoint or ()),
            "expected_status": expected_status,
            "assertion": assert_json,
            "timeout": timeout,
            "network": network,
            "allow_hosts": tuple(allow_host or ()),
            "preview": preview,
        },
        output_format,
    )


@api_app.command("compare")
def compare(
    target: str = typer.Argument(...),
    other: str = typer.Option(..., "--other"),
    network: bool = typer.Option(False, "--network"),
    allow_host: Annotated[list[str] | None, typer.Option("--allow-host")] = None,
    preview: bool = typer.Option(False, "--preview"),
    output_format: str = _format_option(),
) -> None:
    _dispatch(
        "compare",
        {
            "target": target,
            "other": other,
            "network": network,
            "allow_hosts": tuple(allow_host or ()),
            "preview": preview,
        },
        output_format,
    )


@api_app.command("validate")
def validate(
    target: str = typer.Argument(...),
    schema: str | None = typer.Option(None, "--schema"),
    schema_file: str | None = typer.Option(None, "--schema-file"),
    network: bool = typer.Option(False, "--network"),
    allow_host: Annotated[list[str] | None, typer.Option("--allow-host")] = None,
    preview: bool = typer.Option(False, "--preview"),
    output_format: str = _format_option(),
) -> None:
    _dispatch(
        "validate",
        {
            "target": target,
            "schema": schema,
            "schema_file": schema_file,
            "network": network,
            "allow_hosts": tuple(allow_host or ()),
            "preview": preview,
        },
        output_format,
    )


@api_app.command("benchmark")
def benchmark(
    target: str = typer.Argument(...),
    method: str = typer.Option("GET", "--method"),
    count: int = typer.Option(5, "--count", min=1, max=100),
    concurrency: int = typer.Option(1, "--concurrency", min=1, max=4),
    timeout: float = typer.Option(10.0, "--timeout", min=0.1, max=30.0),
    network: bool = typer.Option(False, "--network"),
    allow_host: Annotated[list[str] | None, typer.Option("--allow-host")] = None,
    preview: bool = typer.Option(False, "--preview"),
    output_format: str = _format_option(),
) -> None:
    _dispatch(
        "benchmark",
        {
            "target": target,
            "method": method,
            "count": count,
            "concurrency": concurrency,
            "timeout": timeout,
            "network": network,
            "allow_hosts": tuple(allow_host or ()),
            "preview": preview,
        },
        output_format,
    )
