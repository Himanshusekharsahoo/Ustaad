from __future__ import annotations

# Typer callbacks and dynamic command dispatch follow existing command modules.
# pyright: reportUnknownVariableType=false, reportUnknownArgumentType=false, reportArgumentType=false, reportUnknownParameterType=false, reportUnknownMemberType=false, reportRedeclaration=false
import os
import sys
from pathlib import Path
from typing import Annotated

import typer

from ustaad.core import Effect, Mode
from ustaad.core.contracts import CommandResult, ExecutionContext, Grants
from ustaad.core.registry import CommandDescriptor
from ustaad.utilities import scaffold as engine


def _handle(name: str, data: dict[str, object], ctx: ExecutionContext) -> CommandResult:
    values = dict(data)
    target = str(values.pop("target", "."))
    return getattr(engine, "run_" + name)(ctx, target, **values)


def _descriptor(name: str) -> CommandDescriptor:
    return CommandDescriptor(
        "scaffold",
        name,
        "Scaffold " + name,
        lambda value: value,
        lambda value, ctx, command=name: _handle(command, value, ctx),
        capabilities=Grants(frozenset({Effect.READ, Effect.CREATE}), frozenset(), True),
        formats=("human", "json"),
    )


SCAFFOLD_DESCRIPTORS = tuple(
    _descriptor(name) for name in ("list", "inspect", "preview", "create", "validate")
)
scaffold_app = typer.Typer(
    name="scaffold",
    help="Offline project scaffolding from bundled templates.",
    no_args_is_help=True,
    add_completion=False,
)


def _path(raw: str) -> Path:
    candidate = Path(raw)
    return Path(
        os.path.abspath(
            str(candidate if candidate.is_absolute() else Path.cwd() / candidate)
        )
    )


def _dispatch(
    name: str,
    target: str,
    values: dict[str, object],
    output_format: str,
    *,
    destination: str | None = None,
    preview: bool = False,
    confirm: bool = False,
) -> None:
    from ustaad.cli import compose, dispatch

    values = dict(values)
    values["target"] = target
    targets = {Path.cwd()}
    if destination:
        targets.add(_path(destination))
    if name == "validate" and target not in {
        "python-app",
        "fastapi-backend",
        "node-app",
        "express-backend",
        "python-cli",
    }:
        targets.add(_path(target))
    if name in {"preview", "create"} and destination:
        values["destination"] = destination
    mode = Mode.INSPECT
    if preview:
        mode = Mode.PREVIEW
    elif name == "create" and confirm:
        mode = Mode.EXECUTE
    code = dispatch(
        compose(),
        f"scaffold.{name}",
        values,
        cwd=Path.cwd(),
        root=Path.cwd(),
        output=sys.stdout.buffer,
        diagnostic=sys.stderr.buffer,
        mode=mode,
        grants=Grants(
            frozenset({Effect.READ, Effect.CREATE}), frozenset(targets), True
        ),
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


@scaffold_app.command("list")
def list_templates(output_format: str = _format_option()) -> None:
    _dispatch("list", ".", {}, output_format)


@scaffold_app.command("inspect")
def inspect_template(
    template: str = typer.Argument(...), output_format: str = _format_option()
) -> None:
    _dispatch("inspect", template, {}, output_format)


@scaffold_app.command("preview")
def preview(
    template: str = typer.Argument(...),
    destination: str = typer.Option(..., "--destination", "-d"),
    variable: Annotated[list[str] | None, typer.Option("--var", "-v")] = None,
    output_format: str = _format_option(),
) -> None:
    _dispatch(
        "preview",
        template,
        {"variables": tuple(variable or ())},
        output_format,
        destination=destination,
        preview=True,
    )


@scaffold_app.command("create")
def create(
    template: str = typer.Argument(...),
    destination: str = typer.Option(..., "--destination", "-d"),
    variable: Annotated[list[str] | None, typer.Option("--var", "-v")] = None,
    confirm: bool = typer.Option(False, "--confirm"),
    output_format: str = _format_option(),
) -> None:
    _dispatch(
        "create",
        template,
        {"variables": tuple(variable or ()), "confirm": confirm},
        output_format,
        destination=destination,
        confirm=confirm,
    )


@scaffold_app.command("validate")
def validate(
    target: str = typer.Argument(...),
    template: str | None = typer.Option(None, "--template"),
    variable: Annotated[list[str] | None, typer.Option("--var", "-v")] = None,
    output_format: str = _format_option(),
) -> None:
    _dispatch(
        "validate",
        target,
        {"template": template, "variables": tuple(variable or ())},
        output_format,
    )
