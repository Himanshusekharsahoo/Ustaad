from __future__ import annotations

# Typer callbacks and platform-dependent system records follow existing command modules.
# pyright: reportUnknownVariableType=false, reportUnknownArgumentType=false, reportArgumentType=false, reportUnknownParameterType=false, reportRedeclaration=false
from pathlib import Path
from typing import Annotated

import typer

from ustaad.core import Effect, Mode
from ustaad.core.contracts import CommandResult, ExecutionContext, Grants
from ustaad.core.registry import CommandDescriptor
from ustaad.utilities import system as engine


def _handle(name: str, data: dict[str, object], ctx: ExecutionContext) -> CommandResult:
    values = dict(data)
    return getattr(engine, "run_" + name)(ctx, **values)


def _descriptor(name: str) -> CommandDescriptor:
    return CommandDescriptor(
        "system",
        name,
        "System " + name,
        lambda value: value,
        lambda value, ctx, command=name: _handle(command, value, ctx),
        capabilities=Grants(frozenset({Effect.READ}), frozenset(), True),
        formats=("human", "json"),
    )


SYSTEM_DESCRIPTORS = tuple(
    _descriptor(name)
    for name in ("info", "disk", "memory", "ports", "processes", "tools", "doctor")
)
system_app = typer.Typer(
    name="system", help="Read-only system diagnostics.", no_args_is_help=True
)


def _dispatch(name: str, values: dict[str, object], output_format: str) -> None:
    import sys

    from ustaad.cli import compose, dispatch

    code = dispatch(
        compose(),
        f"system.{name}",
        values,
        cwd=Path.cwd(),
        root=Path.cwd(),
        output=sys.stdout.buffer,
        diagnostic=sys.stderr.buffer,
        mode=Mode.INSPECT,
        grants=Grants(
            frozenset({Effect.READ}), frozenset({Path.cwd().resolve()}), True
        ),
        options={"format": output_format},
    )
    raise typer.Exit(code=int(code))


def _command(name: str) -> None:
    if name == "disk":

        def f(
            path_filter: str | None = typer.Option(None, "--path"),
            low_threshold: float = typer.Option(
                10.0, "--low-threshold", min=0, max=100
            ),
            output_format: str = typer.Option("human", "--format"),
        ) -> None:
            _dispatch(
                name,
                {"path_filter": path_filter, "low_threshold": low_threshold},
                output_format,
            )
    elif name == "memory":

        def f(
            limit: int = typer.Option(10, "--limit", min=1),
            output_format: str = typer.Option("human", "--format"),
        ) -> None:
            _dispatch(name, {"limit": limit}, output_format)
    elif name == "ports":

        def f(
            port: int | None = typer.Option(None, "--port", min=1, max=65535),
            protocol: str | None = typer.Option(None, "--protocol"),
            output_format: str = typer.Option("human", "--format"),
        ) -> None:
            _dispatch(name, {"port": port, "protocol": protocol}, output_format)
    elif name == "processes":

        def f(
            name_filter: str | None = typer.Option(None, "--name"),
            status: str | None = typer.Option(None, "--status"),
            sort: str = typer.Option("pid", "--sort"),
            limit: int = typer.Option(50, "--limit", min=1),
            output_format: str = typer.Option("human", "--format"),
        ) -> None:
            _dispatch(
                name,
                {"name": name_filter, "status": status, "sort": sort, "limit": limit},
                output_format,
            )
    elif name == "tools":

        def f(
            tool: Annotated[list[str] | None, typer.Option("--tool")] = None,
            output_format: str = typer.Option("human", "--format"),
        ) -> None:
            _dispatch(name, {"tools": tuple(tool or ())}, output_format)
    elif name == "doctor":

        def f(
            ports: bool = typer.Option(False, "--ports"),
            output_format: str = typer.Option("human", "--format"),
        ) -> None:
            _dispatch(name, {"ports": ports}, output_format)
    else:

        def f(output_format: str = typer.Option("human", "--format")) -> None:
            _dispatch(name, {}, output_format)

    f.__name__ = name
    system_app.command(name)(f)


for _name in ("info", "disk", "memory", "ports", "processes", "tools", "doctor"):
    _command(_name)
