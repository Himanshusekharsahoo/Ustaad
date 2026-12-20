from __future__ import annotations

# Typer callbacks and dynamic debug payloads follow existing command modules.
# pyright: reportUnknownVariableType=false, reportUnknownArgumentType=false, reportArgumentType=false, reportUnknownParameterType=false, reportRedeclaration=false
import sys
from pathlib import Path

import typer

from ustaad.core import Effect, Mode
from ustaad.core.contracts import CommandResult, ExecutionContext, Grants
from ustaad.core.registry import CommandDescriptor
from ustaad.utilities import debug as engine


def _handle(name: str, data: dict[str, object], ctx: ExecutionContext) -> CommandResult:
    values = dict(data)
    target = str(values.pop("target", ""))
    return getattr(engine, "run_" + name)(ctx, target, **values)


def _descriptor(name: str) -> CommandDescriptor:
    return CommandDescriptor(
        "debug",
        name,
        "Debug " + name,
        lambda value: value,
        lambda value, ctx, command=name: _handle(command, value, ctx),
        capabilities=Grants(frozenset({Effect.READ, Effect.CREATE}), frozenset(), True),
        formats=("human", "json"),
    )


DEBUG_DESCRIPTORS = tuple(
    _descriptor(name)
    for name in ("jwt", "regex", "url", "timestamp", "encode", "headers")
)
debug_app = typer.Typer(
    name="debug", help="Offline developer diagnostics.", no_args_is_help=True
)


def _dispatch(
    name: str,
    target: str,
    values: dict[str, object],
    output_format: str,
    *,
    input_paths: tuple[str, ...] = (),
    preview: bool = False,
) -> None:
    from ustaad.cli import compose, dispatch

    values["target"] = target
    paths = input_paths or ((target,) if target else ())
    resolved = {
        (Path(value) if Path(value).is_absolute() else Path.cwd() / value).resolve()
        for value in paths
    }
    output = values.get("output")
    if isinstance(output, str):
        output_path = (
            Path(output) if Path(output).is_absolute() else Path.cwd() / output
        )
        resolved.add(output_path.resolve())
    writes = bool(output)
    code = dispatch(
        compose(),
        f"debug.{name}",
        values,
        cwd=Path.cwd(),
        root=Path.cwd(),
        output=sys.stdout.buffer,
        diagnostic=sys.stderr.buffer,
        mode=Mode.PREVIEW if preview else (Mode.EXECUTE if writes else Mode.INSPECT),
        grants=Grants(
            frozenset({Effect.READ, Effect.CREATE} if writes else {Effect.READ}),
            frozenset(resolved),
            True,
        ),
        options={"format": output_format},
    )
    raise typer.Exit(code=int(code))


def _command(name: str) -> None:
    if name == "jwt":

        def f(
            token: str | None = typer.Option(None, "--token"),
            input_path: str | None = typer.Option(None, "--input"),
            use_stdin: bool = typer.Option(False, "--stdin"),
            output_format: str = typer.Option("human", "--format"),
        ) -> None:
            _dispatch(
                name,
                "",
                {
                    "token": token,
                    "input_path": input_path,
                    "stdin_text": sys.stdin.read() if use_stdin else None,
                },
                output_format,
                input_paths=(input_path,) if input_path else (),
            )
    elif name == "regex":

        def f(
            pattern: str = typer.Option(..., "--pattern"),
            text: str | None = typer.Option(None, "--text"),
            input_path: str | None = typer.Option(None, "--input"),
            use_stdin: bool = typer.Option(False, "--stdin"),
            flags: str = typer.Option("", "--flags"),
            replacement: str | None = typer.Option(None, "--replacement"),
            timeout_ms: int = typer.Option(2000, "--timeout-ms", min=1, max=5000),
            output_format: str = typer.Option("human", "--format"),
        ) -> None:
            _dispatch(
                name,
                "",
                {
                    "pattern": pattern,
                    "text": text,
                    "input_path": input_path,
                    "stdin_text": sys.stdin.read() if use_stdin else None,
                    "flags": flags,
                    "replacement": replacement,
                    "timeout_ms": timeout_ms,
                },
                output_format,
                input_paths=(input_path,) if input_path else (),
            )
    elif name == "url":

        def f(
            url: str | None = typer.Option(None, "--url"),
            input_path: str | None = typer.Option(None, "--input"),
            use_stdin: bool = typer.Option(False, "--stdin"),
            output_format: str = typer.Option("human", "--format"),
        ) -> None:
            _dispatch(
                name,
                "",
                {
                    "url": url,
                    "input_path": input_path,
                    "stdin_text": sys.stdin.read() if use_stdin else None,
                },
                output_format,
                input_paths=(input_path,) if input_path else (),
            )
    elif name == "timestamp":

        def f(
            value: str = typer.Argument(...),
            unit: str = typer.Option("auto", "--unit"),
            timezone_name: str | None = typer.Option(None, "--timezone"),
            other: str | None = typer.Option(None, "--other"),
            relative: bool = typer.Option(False, "--relative"),
            output_format: str = typer.Option("human", "--format"),
        ) -> None:
            _dispatch(
                name,
                value,
                {
                    "value": value,
                    "unit": unit,
                    "timezone_name": timezone_name,
                    "other": other,
                    "relative": relative,
                },
                output_format,
            )
    elif name == "encode":

        def f(
            value: str | None = typer.Option(None, "--value"),
            input_path: str | None = typer.Option(None, "--input"),
            use_stdin: bool = typer.Option(False, "--stdin"),
            encoding: str = typer.Option("base64", "--encoding"),
            operation: str = typer.Option("encode", "--operation"),
            output: str | None = typer.Option(None, "--output", "-o"),
            preview: bool = typer.Option(False, "--preview"),
            strict: bool = typer.Option(True, "--strict/--permissive"),
            output_format: str = typer.Option("human", "--format"),
        ) -> None:
            _dispatch(
                name,
                "",
                {
                    "value": value,
                    "input_path": input_path,
                    "stdin_text": sys.stdin.read() if use_stdin else None,
                    "encoding": encoding,
                    "operation": operation,
                    "output": output,
                    "preview": preview,
                    "strict": strict,
                },
                output_format,
                input_paths=(input_path,) if input_path else (),
                preview=preview,
            )
    else:

        def f(
            value: str | None = typer.Option(None, "--value"),
            input_path: str | None = typer.Option(None, "--input"),
            use_stdin: bool = typer.Option(False, "--stdin"),
            output_format: str = typer.Option("human", "--format"),
        ) -> None:
            _dispatch(
                name,
                "",
                {
                    "value": value,
                    "input_path": input_path,
                    "stdin_text": sys.stdin.read() if use_stdin else None,
                },
                output_format,
                input_paths=(input_path,) if input_path else (),
            )

    f.__name__ = name
    debug_app.command(name)(f)


for _name in ("jwt", "regex", "url", "timestamp", "encode", "headers"):
    _command(_name)
