"""Project Toolkit commands."""

# Typer callback signatures and the shared descriptor protocol are dynamically
# typed in the same way as the existing command modules.
# pyright: reportUnknownVariableType=false, reportUnknownArgumentType=false, reportArgumentType=false, reportUnknownMemberType=false, reportUnknownParameterType=false, reportMissingParameterType=false, reportIndexIssue=false

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import typer

from ustaad.core import Effect, Mode
from ustaad.core.contracts import CommandResult, ExecutionContext, Grants
from ustaad.core.registry import CommandDescriptor
from ustaad.utilities import project as engine


def _handle(name: str, data: dict[str, object], ctx: ExecutionContext) -> CommandResult:
    values = dict(data)
    target = str(values.pop("target", "."))
    return getattr(engine, "run_" + name)(ctx, target, **values)


def _descriptor(name: str) -> CommandDescriptor:
    return CommandDescriptor(
        "project",
        name,
        name.title(),
        lambda data: data,
        lambda data, ctx, command=name: _handle(command, data, ctx),
        capabilities=Grants(frozenset({Effect.READ}), frozenset(), True),
        formats=("human", "json"),
    )


PROJECT_DESCRIPTORS = tuple(
    _descriptor(name)
    for name in ("detect", "structure", "dependencies", "health", "audit")
)
project_app = typer.Typer(
    name="project",
    help="Static project analysis.",
    no_args_is_help=True,
    add_completion=False,
)


def _dispatch(
    name: str,
    target: str,
    fmt: str,
    include: list[str] | None,
    exclude: list[str] | None,
    include_hidden: bool,
    no_gitignore: bool,
    limit: int | None,
) -> None:
    import sys

    from ustaad.cli import compose, dispatch

    p = (Path(target) if Path(target).is_absolute() else Path.cwd() / target).resolve()
    code = dispatch(
        compose(),
        f"project.{name}",
        {
            "target": target,
            "include": tuple(include or ()),
            "exclude": tuple(exclude or ()),
            "include_hidden": include_hidden,
            "no_gitignore": no_gitignore,
            "limit": limit,
        },
        cwd=Path.cwd(),
        root=Path.cwd(),
        output=sys.stdout.buffer,
        diagnostic=sys.stderr.buffer,
        mode=Mode.INSPECT,
        grants=Grants(frozenset({Effect.READ}), frozenset({p}), True),
        options={"format": fmt},
    )
    raise typer.Exit(code=int(code))


def _command(name: str) -> None:
    def f(
        target: str = typer.Argument("."),
        output_format: str = typer.Option("human", "--format"),
        include: Annotated[list[str] | None, typer.Option("--include")] = None,
        exclude: Annotated[list[str] | None, typer.Option("--exclude")] = None,
        include_hidden: bool = typer.Option(
            True, "--include-hidden/--no-include-hidden"
        ),
        no_gitignore: bool = typer.Option(False, "--no-gitignore"),
        limit: int | None = typer.Option(None, "--limit", min=1),
    ):
        _dispatch(
            name,
            target,
            output_format,
            include,
            exclude,
            include_hidden,
            no_gitignore,
            limit,
        )

    f.__name__ = name
    project_app.command(name)(f)


for _n in ("detect", "structure", "dependencies", "health", "audit"):
    _command(_n)
