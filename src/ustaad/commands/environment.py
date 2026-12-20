from __future__ import annotations

# Typer callback signatures and dynamic command dispatch match existing command modules.
# pyright: reportUnknownVariableType=false, reportUnknownArgumentType=false, reportArgumentType=false, reportUnknownParameterType=false, reportRedeclaration=false
from pathlib import Path
from typing import Annotated

import typer

from ustaad.core import Effect, Mode
from ustaad.core.contracts import Cause, CommandResult, ExecutionContext, Grants
from ustaad.core.registry import CommandDescriptor
from ustaad.core.traversal import TraversalFailure
from ustaad.exit_codes import ExitCode
from ustaad.utilities import environment as engine


def _handle(name: str, data: dict[str, object], ctx: ExecutionContext) -> CommandResult:
    values = dict(data)
    target = str(values.pop("target", ".env"))
    try:
        return getattr(engine, "run_" + name)(ctx, target, **values)
    except TraversalFailure as exc:
        cause = Cause(0, 0, exc.code, exc.kind)
    except UnicodeDecodeError:
        cause = Cause(0, 0, ExitCode.INPUT_ERROR, "invalid-encoding")
    return CommandResult(ctx.command_id, errors=(cause,))


def _descriptor(name: str) -> CommandDescriptor:
    return CommandDescriptor(
        "env",
        name,
        "Environment " + name,
        lambda x: x,
        lambda d, c, n=name: _handle(n, d, c),
        capabilities=Grants(frozenset({Effect.READ}), frozenset(), True),
        formats=("human", "json"),
    )


ENV_DESCRIPTORS = tuple(
    _descriptor(n) for n in ("check", "compare", "missing", "dependencies", "doctor")
)
env_app = typer.Typer(
    name="env",
    help="Static environment diagnostics.",
    no_args_is_help=True,
    add_completion=False,
)


def _command(name: str) -> None:
    def invoke(target: str, values: dict[str, object], output_format: str) -> None:
        import sys

        from ustaad.cli import compose, dispatch

        values["target"] = target
        targets = {Path.cwd() / target}
        for key in ("other", "reference"):
            value = values.get(key)
            if isinstance(value, str):
                targets.add(Path.cwd() / value)
        code = dispatch(
            compose(),
            f"env.{name}",
            values,
            cwd=Path.cwd(),
            root=Path.cwd(),
            output=sys.stdout.buffer,
            diagnostic=sys.stderr.buffer,
            mode=Mode.INSPECT,
            grants=Grants(
                frozenset({Effect.READ}), frozenset(targets), name == "dependencies"
            ),
            options={"format": output_format},
        )
        raise typer.Exit(code=int(code))

    if name == "compare":

        def f(
            target: str = typer.Argument(".env"),
            other: str = typer.Option(..., "--other"),
            output_format: str = typer.Option("human", "--format"),
        ) -> None:
            invoke(target, {"other": other}, output_format)
    elif name == "missing":

        def f(
            target: str = typer.Argument(".env"),
            required: Annotated[list[str] | None, typer.Option("--required")] = None,
            reference: str | None = typer.Option(None, "--reference"),
            process_env: bool = typer.Option(False, "--process-env"),
            output_format: str = typer.Option("human", "--format"),
        ) -> None:
            invoke(
                target,
                {
                    "required": tuple(required or ()),
                    "reference": reference,
                    "process_env": process_env,
                },
                output_format,
            )
    elif name == "dependencies":

        def f(
            target: str = typer.Argument("."),
            probe: Annotated[list[str] | None, typer.Option("--probe")] = None,
            output_format: str = typer.Option("human", "--format"),
        ) -> None:
            invoke(target, {"probe": tuple(probe or ())}, output_format)
    else:

        def f(
            target: str = typer.Argument(".env"),
            output_format: str = typer.Option("human", "--format"),
        ) -> None:
            invoke(target, {}, output_format)

    f.__name__ = name
    env_app.command(name)(f)


for _name in ("check", "compare", "missing", "dependencies", "doctor"):
    _command(_name)
