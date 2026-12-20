from __future__ import annotations

# Typer callbacks and redacted secret records are intentionally dynamic.
# pyright: reportUnknownVariableType=false, reportUnknownArgumentType=false, reportArgumentType=false, reportUnknownParameterType=false, reportRedeclaration=false, reportUnknownMemberType=false
from pathlib import Path
from typing import Annotated

import typer

from ustaad.core import Effect, Mode
from ustaad.core.contracts import CommandResult, ExecutionContext, Grants
from ustaad.core.registry import CommandDescriptor
from ustaad.utilities import secrets as engine


def _handle(name: str, data: dict[str, object], ctx: ExecutionContext) -> CommandResult:
    values = dict(data)
    target = str(values.pop("target", "."))
    return getattr(engine, "run_" + name)(ctx, target, **values)


def _descriptor(name: str) -> CommandDescriptor:
    return CommandDescriptor(
        "secrets",
        name,
        "Secrets " + name,
        lambda value: value,
        lambda value, ctx, command=name: _handle(command, value, ctx),
        capabilities=Grants(frozenset({Effect.READ, Effect.CREATE}), frozenset(), True),
        formats=("human", "json"),
    )


SECRETS_DESCRIPTORS = tuple(_descriptor(name) for name in ("scan", "staged", "report"))
secrets_app = typer.Typer(
    name="secrets",
    help="Offline, redacted secret-pattern inspection.",
    no_args_is_help=True,
    add_completion=False,
)


def _dispatch(
    name: str,
    values: dict[str, object],
    output_format: str,
    *,
    preview: bool = False,
) -> None:
    import sys

    from ustaad.cli import compose, dispatch

    target = str(values.get("target", "."))
    target_path = (
        Path(target) if Path(target).is_absolute() else Path.cwd() / target
    ).absolute()
    targets = {target_path}
    output = values.get("output")
    if isinstance(output, str):
        output_path = (
            Path(output) if Path(output).is_absolute() else Path.cwd() / output
        )
        targets.add(output_path.absolute())
    has_output = isinstance(output, str) and bool(output)
    mode = Mode.PREVIEW if preview else Mode.EXECUTE if has_output else Mode.INSPECT
    effects = {Effect.READ, Effect.CREATE} if has_output else {Effect.READ}
    code = dispatch(
        compose(),
        f"secrets.{name}",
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


def _command(name: str) -> None:
    if name == "scan":

        def f(
            target: str = typer.Argument("."),
            include: Annotated[list[str] | None, typer.Option("--include")] = None,
            exclude: Annotated[list[str] | None, typer.Option("--exclude")] = None,
            output_format: str = typer.Option(
                "human",
                "--format",
                metavar="[plain|human|json]",
                help="Result output format: plain, human, or json.",
            ),
        ) -> None:
            _dispatch(
                name,
                {
                    "target": target,
                    "include": tuple(include or ()),
                    "exclude": tuple(exclude or ()),
                },
                output_format,
            )
    elif name == "staged":

        def f(
            target: str = typer.Argument("."),
            output_format: str = typer.Option(
                "human",
                "--format",
                metavar="[plain|human|json]",
                help="Result output format: plain, human, or json.",
            ),
        ) -> None:
            _dispatch(name, {"target": target}, output_format)
    else:

        def f(
            target: str = typer.Argument("."),
            staged: bool = typer.Option(False, "--staged"),
            output: str | None = typer.Option(None, "--output", "-o"),
            preview: bool = typer.Option(False, "--preview"),
            output_format: str = typer.Option(
                "human",
                "--format",
                metavar="[plain|human|json]",
                help="Result output format: plain, human, or json.",
            ),
        ) -> None:
            if preview and output is None:
                raise typer.BadParameter("--preview requires --output")
            _dispatch(
                name,
                {
                    "target": target,
                    "staged": staged,
                    "output": output,
                },
                output_format,
                preview=preview,
            )

    f.__name__ = name
    secrets_app.command(name)(f)


for _name in ("scan", "staged", "report"):
    _command(_name)
