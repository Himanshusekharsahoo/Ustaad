from __future__ import annotations

# Typer callbacks and workflow payloads follow existing dynamic command modules.
# pyright: reportUnknownVariableType=false, reportUnknownArgumentType=false, reportArgumentType=false, reportUnknownParameterType=false, reportUnknownMemberType=false, reportRedeclaration=false
import os
import sys
from pathlib import Path
from typing import Annotated

import typer

from ustaad.core import Effect, Mode
from ustaad.core.contracts import CommandResult, ExecutionContext, Grants
from ustaad.core.registry import CommandDescriptor
from ustaad.utilities import workflow as engine


def _handle(name: str, data: dict[str, object], ctx: ExecutionContext) -> CommandResult:
    values = dict(data)
    target = str(values.pop("target", "."))
    return getattr(engine, "run_" + name)(ctx, target, **values)


def _descriptor(name: str) -> CommandDescriptor:
    return CommandDescriptor(
        "workflow",
        name,
        "Workflow " + name,
        lambda value: value,
        lambda value, ctx, command=name: _handle(command, value, ctx),
        capabilities=Grants(frozenset({Effect.READ}), frozenset(), True),
        formats=("human", "json"),
    )


WORKFLOW_DESCRIPTORS = tuple(
    _descriptor(name) for name in ("list", "show", "validate", "preview", "run")
)
workflow_app = typer.Typer(
    name="workflow",
    help="Offline, bounded workflow orchestration.",
    no_args_is_help=True,
    add_completion=False,
)


_BUILTIN_IDS = {
    "codebase-overview",
    "environment-dependencies",
    "pre-push-safety",
    "project-health",
}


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
    definitions: tuple[str, ...] = (),
    allow_paths: tuple[str, ...] = (),
    preview: bool = False,
) -> None:
    from ustaad.cli import compose, dispatch

    values = dict(values)
    values["target"] = target
    if definitions:
        values["definitions"] = definitions
    targets = {Path.cwd()}
    if target not in _BUILTIN_IDS:
        targets.add(_path(target))
    for item in definitions:
        targets.add(_path(item))
    for item in allow_paths:
        targets.add(_path(item))
    mode = Mode.PREVIEW if preview else Mode.INSPECT
    code = dispatch(
        compose(),
        f"workflow.{name}",
        values,
        cwd=Path.cwd(),
        root=Path.cwd(),
        output=sys.stdout.buffer,
        diagnostic=sys.stderr.buffer,
        mode=mode,
        grants=Grants(frozenset({Effect.READ}), frozenset(targets), True),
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


@workflow_app.command("list")
def list_workflows(
    definition: Annotated[list[str] | None, typer.Option("--definition", "-d")] = None,
    output_format: str = _format_option(),
) -> None:
    _dispatch("list", ".", {}, output_format, definitions=tuple(definition or ()))


@workflow_app.command("show")
def show(
    target: str = typer.Argument(...), output_format: str = _format_option()
) -> None:
    _dispatch("show", target, {}, output_format)


@workflow_app.command("validate")
def validate(
    target: str = typer.Argument(...),
    variable: Annotated[list[str] | None, typer.Option("--var", "-v")] = None,
    allow_path: Annotated[list[str] | None, typer.Option("--allow-path")] = None,
    output_format: str = _format_option(),
) -> None:
    _dispatch(
        "validate",
        target,
        {"variables": tuple(variable or ())},
        output_format,
        allow_paths=tuple(allow_path or ()),
    )


@workflow_app.command("preview")
def preview(
    target: str = typer.Argument(...),
    variable: Annotated[list[str] | None, typer.Option("--var", "-v")] = None,
    allow_path: Annotated[list[str] | None, typer.Option("--allow-path")] = None,
    output_format: str = _format_option(),
) -> None:
    _dispatch(
        "preview",
        target,
        {"variables": tuple(variable or ())},
        output_format,
        allow_paths=tuple(allow_path or ()),
        preview=True,
    )


@workflow_app.command("run")
def run(
    target: str = typer.Argument(...),
    variable: Annotated[list[str] | None, typer.Option("--var", "-v")] = None,
    allow_path: Annotated[list[str] | None, typer.Option("--allow-path")] = None,
    output_format: str = _format_option(),
) -> None:
    _dispatch(
        "run",
        target,
        {"variables": tuple(variable or ())},
        output_format,
        allow_paths=tuple(allow_path or ()),
    )
