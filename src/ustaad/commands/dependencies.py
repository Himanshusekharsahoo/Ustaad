from __future__ import annotations

# Dependency command payloads are intentionally JSON-shaped and bounded.
# pyright: reportUnknownVariableType=false, reportUnknownArgumentType=false, reportArgumentType=false, reportUnknownParameterType=false, reportUnknownMemberType=false, reportRedeclaration=false
from pathlib import Path

import typer

from ustaad.core import Effect, Mode
from ustaad.core.contracts import CommandResult, ExecutionContext, Grants
from ustaad.core.registry import CommandDescriptor
from ustaad.utilities import dependencies as engine


def _handle(name: str, data: dict[str, object], ctx: ExecutionContext) -> CommandResult:
    values = dict(data)
    target = str(values.pop("target", "."))
    return getattr(engine, "run_" + name)(ctx, target, **values)


def _descriptor(name: str) -> CommandDescriptor:
    return CommandDescriptor(
        "deps",
        name,
        "Dependency " + name,
        lambda value: value,
        lambda value, ctx, command=name: _handle(command, value, ctx),
        capabilities=Grants(frozenset({Effect.READ}), frozenset(), True),
        formats=("human", "json"),
    )


DEPENDENCY_DESCRIPTORS = tuple(
    _descriptor(name)
    for name in ("tree", "compare", "conflicts", "licenses", "unused", "outdated")
)
dependencies_app = typer.Typer(
    name="deps",
    help="Offline dependency analysis.",
    no_args_is_help=True,
    add_completion=False,
)


def _dispatch(name: str, values: dict[str, object], output_format: str) -> None:
    import sys

    from ustaad.cli import compose, dispatch

    target = str(values.get("target", "."))
    paths = {
        (Path(target) if Path(target).is_absolute() else Path.cwd() / target).resolve()
    }
    other = values.get("other")
    if isinstance(other, str):
        paths.add(
            (Path(other) if Path(other).is_absolute() else Path.cwd() / other).resolve()
        )
    code = dispatch(
        compose(),
        f"deps.{name}",
        values,
        cwd=Path.cwd(),
        root=Path.cwd(),
        output=sys.stdout.buffer,
        diagnostic=sys.stderr.buffer,
        mode=Mode.INSPECT,
        grants=Grants(frozenset({Effect.READ}), frozenset(paths), True),
        options={"format": "human" if output_format == "plain" else output_format},
    )
    raise typer.Exit(code=int(code))


def _command(name: str) -> None:
    if name == "tree":

        def f(
            target: str = typer.Argument("."),
            depth: int = typer.Option(3, "--depth", min=0),
            include_development: bool = typer.Option(False, "--include-development"),
            output_format: str = typer.Option(
                "human", "--format", metavar="[plain|human|json]"
            ),
        ) -> None:
            _dispatch(
                name,
                {
                    "target": target,
                    "depth": depth,
                    "include_dev": include_development,
                },
                output_format,
            )
    elif name == "compare":

        def f(
            target: str = typer.Argument("."),
            other: str = typer.Option(..., "--other"),
            output_format: str = typer.Option(
                "human", "--format", metavar="[plain|human|json]"
            ),
        ) -> None:
            _dispatch(name, {"target": target, "other": other}, output_format)
    else:

        def f(
            target: str = typer.Argument("."),
            output_format: str = typer.Option(
                "human", "--format", metavar="[plain|human|json]"
            ),
        ) -> None:
            _dispatch(name, {"target": target}, output_format)

    f.__name__ = name
    dependencies_app.command(name)(f)


for _name in ("tree", "compare", "conflicts", "licenses", "unused", "outdated"):
    _command(_name)
