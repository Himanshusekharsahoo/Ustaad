from __future__ import annotations

# Typer callbacks and cleanup plans use the existing command descriptor protocol.
# pyright: reportUnknownVariableType=false, reportUnknownArgumentType=false, reportArgumentType=false, reportUnknownParameterType=false, reportRedeclaration=false
from pathlib import Path
from typing import Annotated

import typer

from ustaad.core import Effect, Mode
from ustaad.core.contracts import CommandResult, ExecutionContext, Grants
from ustaad.core.registry import CommandDescriptor
from ustaad.utilities import cleanup as engine


def _handle(name: str, data: dict[str, object], ctx: ExecutionContext) -> CommandResult:
    values = dict(data)
    target = str(values.pop("target", "."))
    return getattr(engine, "run_" + name)(ctx, target, **values)


def _descriptor(name: str) -> CommandDescriptor:
    return CommandDescriptor(
        "cleanup",
        name,
        "Cleanup " + name,
        lambda value: value,
        lambda value, ctx, command=name: _handle(command, value, ctx),
        capabilities=Grants(frozenset({Effect.READ}), frozenset(), True),
        formats=("human", "json"),
    )


CLEANUP_DESCRIPTORS = tuple(
    _descriptor(name) for name in ("scan", "preview", "execute", "history", "restore")
)
cleanup_app = typer.Typer(
    name="cleanup", help="Read-only development cleanup planning.", no_args_is_help=True
)


def _dispatch(name: str, values: dict[str, object], output_format: str) -> None:
    import sys

    from ustaad.cli import compose, dispatch

    cwd = Path.cwd()
    grants = Grants()
    # Disabled operations need no target identity or filesystem authorization.
    # Keep the shared dispatch lifecycle, but never resolve their supplied paths.
    if name in {"scan", "preview"}:
        target = Path(str(values.get("target", ".")))
        path = (target if target.is_absolute() else cwd / target).resolve()
        grants = Grants(frozenset({Effect.READ}), frozenset({path}), True)
    code = dispatch(
        compose(),
        f"cleanup.{name}",
        values,
        cwd=cwd,
        root=cwd,
        output=sys.stdout.buffer,
        diagnostic=sys.stderr.buffer,
        mode=Mode.INSPECT,
        grants=grants,
        options={"format": "human" if output_format == "plain" else output_format},
    )
    raise typer.Exit(code=int(code))


def _command(name: str) -> None:
    if name in {"scan", "preview"}:
        if name == "scan":

            def f(
                target: str = typer.Argument("."),
                category: str | None = typer.Option(None, "--category"),
                risk: str | None = typer.Option(None, "--risk"),
                include_dependency: bool = typer.Option(
                    False, "--include-dependencies"
                ),
                include_virtualenv: bool = typer.Option(False, "--include-virtualenv"),
                limit: int = typer.Option(500, "--limit", min=1),
                output_format: str = typer.Option("human", "--format"),
            ) -> None:
                _dispatch(
                    name,
                    {
                        "target": target,
                        "category": category,
                        "risk": risk,
                        "include_dependency": include_dependency,
                        "include_virtualenv": include_virtualenv,
                        "limit": limit,
                    },
                    output_format,
                )

        else:

            def f(
                target: str = typer.Argument("."),
                category: str | None = typer.Option(None, "--category"),
                risk: str | None = typer.Option(None, "--risk"),
                include_dependency: bool = typer.Option(
                    False, "--include-dependencies"
                ),
                include_virtualenv: bool = typer.Option(False, "--include-virtualenv"),
                selected: Annotated[list[str] | None, typer.Option("--select")] = None,
                limit: int = typer.Option(500, "--limit", min=1),
                output_format: str = typer.Option("human", "--format"),
            ) -> None:
                _dispatch(
                    name,
                    {
                        "target": target,
                        "category": category,
                        "risk": risk,
                        "include_dependency": include_dependency,
                        "include_virtualenv": include_virtualenv,
                        "selected": tuple(selected or ()),
                        "limit": limit,
                    },
                    output_format,
                )
    elif name == "execute":

        def f(
            target: str = typer.Argument("."),
            confirm: bool = typer.Option(
                False,
                "--confirm",
                help="Execution remains disabled even with confirmation.",
            ),
            output_format: str = typer.Option(
                "human",
                "--format",
                metavar="[plain|human|json]",
                help="Result output format: plain, human, or json.",
            ),
        ) -> None:
            _dispatch(name, {"target": target, "confirm": confirm}, output_format)
    elif name == "history":

        def f(
            limit: int = typer.Option(50, "--limit", min=1),
            output_format: str = typer.Option(
                "human",
                "--format",
                metavar="[plain|human|json]",
                help="Result output format: plain, human, or json.",
            ),
        ) -> None:
            _dispatch(name, {"target": ".", "limit": limit}, output_format)
    else:

        def f(
            transaction_id: str | None = typer.Argument(None),
            confirm: bool = typer.Option(
                False,
                "--confirm",
                help="Restoration remains disabled even with confirmation.",
            ),
            output_format: str = typer.Option(
                "human",
                "--format",
                metavar="[plain|human|json]",
                help="Result output format: plain, human, or json.",
            ),
        ) -> None:
            _dispatch(
                name,
                {"target": ".", "transaction_id": transaction_id, "confirm": confirm},
                output_format,
            )

    f.__name__ = name
    disabled_help = {
        "execute": "Disabled pending transaction safety acceptance.",
        "history": "Disabled until isolated Cleanup history is available.",
        "restore": "Disabled pending restoration and recovery safety acceptance.",
    }
    cleanup_app.command(name, help=disabled_help.get(name))(f)


for _name in ("scan", "preview", "execute", "history", "restore"):
    _command(_name)
