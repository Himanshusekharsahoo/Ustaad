from __future__ import annotations

# Typer callbacks and dynamic dispatch follow existing command modules.
# pyright: reportUnknownVariableType=false, reportUnknownArgumentType=false, reportArgumentType=false, reportUnknownParameterType=false, reportRedeclaration=false
from pathlib import Path
from typing import Annotated

import typer

from ustaad.core import Effect, Mode
from ustaad.core.contracts import CommandResult, ExecutionContext, Grants
from ustaad.core.registry import CommandDescriptor
from ustaad.utilities import snapshot as engine


def _handle(name: str, data: dict[str, object], ctx: ExecutionContext) -> CommandResult:
    values = dict(data)
    target = str(values.pop("target", "."))
    return getattr(engine, "run_" + name)(ctx, target, **values)


def _descriptor(name: str) -> CommandDescriptor:
    return CommandDescriptor(
        "snapshot",
        name,
        "Snapshot " + name,
        lambda x: x,
        lambda d, c, n=name: _handle(n, d, c),
        capabilities=Grants(frozenset({Effect.READ, Effect.CREATE}), frozenset(), True),
        formats=("human", "json"),
    )


SNAPSHOT_DESCRIPTORS = tuple(
    _descriptor(n) for n in ("create", "tree", "export", "compare", "inspect")
)
snapshot_app = typer.Typer(
    name="snapshot",
    help="Bounded directory snapshots.",
    no_args_is_help=True,
    add_completion=False,
)


def _dispatch(
    name: str,
    target: str,
    values: dict[str, object],
    fmt: str,
    preview: bool = False,
) -> None:
    import sys

    from ustaad.cli import compose, dispatch

    values["target"] = target
    p = (Path(target) if Path(target).is_absolute() else Path.cwd() / target).resolve()
    targets = {p}
    for key in ("other", "output"):
        value = values.get(key)
        if isinstance(value, str):
            q = Path(value) if Path(value).is_absolute() else Path.cwd() / value
            targets.add(q.resolve())
    code = dispatch(
        compose(),
        f"snapshot.{name}",
        values,
        cwd=Path.cwd(),
        root=Path.cwd(),
        output=sys.stdout.buffer,
        diagnostic=sys.stderr.buffer,
        mode=Mode.PREVIEW
        if preview
        else (
            Mode.EXECUTE
            if name in {"create", "export"} and values.get("output")
            else Mode.INSPECT
        ),
        grants=Grants(
            frozenset({Effect.READ, Effect.CREATE}), frozenset(targets), True
        ),
        options={"format": fmt},
    )
    raise typer.Exit(code=int(code))


def _command(name: str) -> None:
    if name == "create":

        def f(
            target: str = typer.Argument("."),
            output: str = typer.Option(..., "--output", "-o"),
            checksum: bool = typer.Option(False, "--checksum"),
            include: Annotated[list[str] | None, typer.Option("--include")] = None,
            exclude: Annotated[list[str] | None, typer.Option("--exclude")] = None,
            include_hidden: bool = typer.Option(False, "--include-hidden"),
            no_gitignore: bool = typer.Option(False, "--no-gitignore"),
            depth: int | None = typer.Option(None, "--depth", min=0),
            preview: bool = typer.Option(False, "--preview"),
            output_format: str = typer.Option("human", "--format"),
        ) -> None:
            _dispatch(
                name,
                target,
                {
                    "output": output,
                    "checksum": checksum,
                    "include": tuple(include or ()),
                    "exclude": tuple(exclude or ()),
                    "include_hidden": include_hidden,
                    "no_gitignore": no_gitignore,
                    "depth": depth,
                },
                output_format,
                preview,
            )
    elif name == "compare":

        def f(
            target: str = typer.Argument(...),
            other: str = typer.Option(..., "--other"),
            metadata: bool = typer.Option(True, "--metadata/--no-metadata"),
            checksums: bool = typer.Option(True, "--checksums/--no-checksums"),
            renames: bool = typer.Option(False, "--renames"),
            output_format: str = typer.Option("human", "--format"),
        ) -> None:
            _dispatch(
                name,
                target,
                {
                    "other": other,
                    "metadata": metadata,
                    "checksums": checksums,
                    "renames": renames,
                },
                output_format,
            )
    elif name == "export":

        def f(
            target: str = typer.Argument(...),
            output: str | None = typer.Option(None, "--output", "-o"),
            export_format: str = typer.Option("json", "--export-format"),
            include: Annotated[list[str] | None, typer.Option("--include")] = None,
            exclude: Annotated[list[str] | None, typer.Option("--exclude")] = None,
            preview: bool = typer.Option(False, "--preview"),
            output_format: str = typer.Option("human", "--format"),
        ) -> None:
            _dispatch(
                name,
                target,
                {
                    "output": output,
                    "format": export_format,
                    "include": tuple(include or ()),
                    "exclude": tuple(exclude or ()),
                },
                output_format,
                preview,
            )
    elif name == "tree":

        def f(
            target: str = typer.Argument(...),
            depth: int | None = typer.Option(None, "--depth", min=0),
            include: Annotated[list[str] | None, typer.Option("--include")] = None,
            exclude: Annotated[list[str] | None, typer.Option("--exclude")] = None,
            sort: str = typer.Option("path", "--sort"),
            sizes: bool = typer.Option(False, "--sizes"),
            output_format: str = typer.Option("human", "--format"),
        ) -> None:
            _dispatch(
                name,
                target,
                {
                    "depth": depth,
                    "include": tuple(include or ()),
                    "exclude": tuple(exclude or ()),
                    "sort": sort,
                    "sizes": sizes,
                },
                output_format,
            )
    else:

        def f(
            target: str = typer.Argument(...),
            largest: int = typer.Option(10, "--largest", min=1),
            output_format: str = typer.Option("human", "--format"),
        ) -> None:
            _dispatch(name, target, {"largest": largest}, output_format)

    f.__name__ = name
    snapshot_app.command(name)(f)


for _name in ("create", "tree", "export", "compare", "inspect"):
    _command(_name)
