from __future__ import annotations

# Typer callbacks and dynamic CSV records follow existing toolkit modules.
# pyright: reportUnknownVariableType=false, reportUnknownArgumentType=false, reportArgumentType=false, reportUnknownParameterType=false, reportRedeclaration=false
from pathlib import Path
from typing import Annotated

import typer

from ustaad.core import Effect, Mode
from ustaad.core.contracts import CommandResult, ExecutionContext, Grants
from ustaad.core.registry import CommandDescriptor
from ustaad.utilities import csv as engine


def _handle(name: str, data: dict[str, object], ctx: ExecutionContext) -> CommandResult:
    values = dict(data)
    target = str(values.pop("target", ""))
    return getattr(engine, "run_" + name)(ctx, target, **values)


def _descriptor(name: str) -> CommandDescriptor:
    return CommandDescriptor(
        "csv",
        name,
        "CSV " + name,
        lambda value: value,
        lambda value, ctx, command=name: _handle(command, value, ctx),
        capabilities=Grants(frozenset({Effect.READ, Effect.CREATE}), frozenset(), True),
        formats=("human", "json"),
    )


CSV_DESCRIPTORS = tuple(
    _descriptor(name)
    for name in (
        "inspect",
        "validate",
        "stats",
        "filter",
        "sort",
        "dedupe",
        "merge",
        "convert",
    )
)
csv_app = typer.Typer(
    name="csv", help="Safe CSV analysis and transformation.", no_args_is_help=True
)


def _dispatch(
    name: str,
    target: str,
    values: dict[str, object],
    output_format: str,
    *,
    paths: tuple[str, ...] = (),
    preview: bool = False,
) -> None:
    import sys

    from ustaad.cli import compose, dispatch

    values["target"] = target
    all_paths = paths or (target,)
    resolved = {
        (Path(value) if Path(value).is_absolute() else Path.cwd() / value).resolve()
        for value in all_paths
    }
    output = values.get("output")
    if isinstance(output, str):
        output_path = (
            Path(output) if Path(output).is_absolute() else Path.cwd() / output
        )
        resolved.add(output_path.resolve())
    writes = name in {"filter", "sort", "dedupe", "merge", "convert"} and bool(output)
    mode = Mode.PREVIEW if preview else (Mode.EXECUTE if writes else Mode.INSPECT)
    effects = {Effect.READ, Effect.CREATE} if writes else {Effect.READ}
    code = dispatch(
        compose(),
        f"csv.{name}",
        values,
        cwd=Path.cwd(),
        root=Path.cwd(),
        output=sys.stdout.buffer,
        diagnostic=sys.stderr.buffer,
        mode=mode,
        grants=Grants(frozenset(effects), frozenset(resolved), True),
        options={"format": output_format},
    )
    raise typer.Exit(code=int(code))


def _command(name: str) -> None:
    if name == "inspect":

        def f(
            target: str = typer.Argument(...),
            sample: int = typer.Option(5, "--sample", min=0),
            delimiter: str | None = typer.Option(None, "--delimiter"),
            header: bool | None = typer.Option(None, "--header/--no-header"),
            output_format: str = typer.Option("human", "--format"),
        ) -> None:
            _dispatch(
                name,
                target,
                {"sample": sample, "delimiter": delimiter, "has_header": header},
                output_format,
            )

    elif name == "validate":

        def f(
            target: str = typer.Argument(...),
            required: Annotated[list[str] | None, typer.Option("--required")] = None,
            types: Annotated[list[str] | None, typer.Option("--type")] = None,
            delimiter: str | None = typer.Option(None, "--delimiter"),
            header: bool | None = typer.Option(None, "--header/--no-header"),
            output_format: str = typer.Option("human", "--format"),
        ) -> None:
            _dispatch(
                name,
                target,
                {
                    "required": tuple(required or ()),
                    "types": tuple(types or ()),
                    "delimiter": delimiter,
                    "has_header": header,
                },
                output_format,
            )

    elif name == "stats":

        def f(
            target: str = typer.Argument(...),
            delimiter: str | None = typer.Option(None, "--delimiter"),
            header: bool | None = typer.Option(None, "--header/--no-header"),
            output_format: str = typer.Option("human", "--format"),
        ) -> None:
            _dispatch(
                name,
                target,
                {"delimiter": delimiter, "has_header": header},
                output_format,
            )

    elif name == "filter":

        def f(
            target: str = typer.Argument(...),
            where: Annotated[list[str] | None, typer.Option("--where")] = None,
            mode: str = typer.Option("and", "--mode"),
            columns: Annotated[list[str] | None, typer.Option("--column")] = None,
            output: str | None = typer.Option(None, "--output", "-o"),
            preview: bool = typer.Option(False, "--preview"),
            reject_formulas: bool = typer.Option(False, "--reject-formulas"),
            output_format: str = typer.Option("human", "--format"),
        ) -> None:
            _dispatch(
                name,
                target,
                {
                    "where": tuple(where or ()),
                    "mode": mode,
                    "columns": tuple(columns or ()),
                    "output": output,
                    "preview": preview,
                    "reject_formulas": reject_formulas,
                },
                output_format,
                preview=preview,
            )

    elif name == "sort":

        def f(
            target: str = typer.Argument(...),
            by: Annotated[list[str] | None, typer.Option("--by")] = None,
            empty: str = typer.Option("last", "--empty"),
            output: str | None = typer.Option(None, "--output", "-o"),
            preview: bool = typer.Option(False, "--preview"),
            output_format: str = typer.Option("human", "--format"),
        ) -> None:
            _dispatch(
                name,
                target,
                {
                    "by": tuple(by or ()),
                    "empty": empty,
                    "output": output,
                    "preview": preview,
                },
                output_format,
                preview=preview,
            )

    elif name == "dedupe":

        def f(
            target: str = typer.Argument(...),
            columns: Annotated[list[str] | None, typer.Option("--column")] = None,
            keep: str = typer.Option("first", "--keep"),
            output: str | None = typer.Option(None, "--output", "-o"),
            preview: bool = typer.Option(False, "--preview"),
            output_format: str = typer.Option("human", "--format"),
        ) -> None:
            _dispatch(
                name,
                target,
                {
                    "columns": tuple(columns or ()),
                    "keep": keep,
                    "output": output,
                    "preview": preview,
                },
                output_format,
                preview=preview,
            )

    elif name == "merge":

        def f(
            inputs: Annotated[list[str], typer.Argument(...)],
            mode: str = typer.Option("strict", "--mode"),
            allow_missing: bool = typer.Option(False, "--allow-missing"),
            source_column: str | None = typer.Option(None, "--source-column"),
            output: str = typer.Option(..., "--output", "-o"),
            preview: bool = typer.Option(False, "--preview"),
            output_format: str = typer.Option("human", "--format"),
        ) -> None:
            target = inputs[0] if inputs else ""
            _dispatch(
                name,
                target,
                {
                    "inputs": tuple(inputs),
                    "mode": mode,
                    "allow_missing": allow_missing,
                    "source_column": source_column,
                    "output": output,
                    "preview": preview,
                },
                output_format,
                paths=tuple(inputs),
                preview=preview,
            )

    else:

        def f(
            target: str = typer.Argument(...),
            to: str = typer.Option("json", "--to"),
            from_format: str = typer.Option("csv", "--from"),
            output: str | None = typer.Option(None, "--output", "-o"),
            preview: bool = typer.Option(False, "--preview"),
            reject_formulas: bool = typer.Option(False, "--reject-formulas"),
            output_format: str = typer.Option("human", "--format"),
        ) -> None:
            _dispatch(
                name,
                target,
                {
                    "to": to,
                    "from_format": from_format,
                    "output": output,
                    "preview": preview,
                    "reject_formulas": reject_formulas,
                },
                output_format,
                preview=preview,
            )

    f.__name__ = name
    csv_app.command(name)(f)


for _name in (
    "inspect",
    "validate",
    "stats",
    "filter",
    "sort",
    "dedupe",
    "merge",
    "convert",
):
    _command(_name)
